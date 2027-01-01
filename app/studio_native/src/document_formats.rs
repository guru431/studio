//! Чтение ограниченных документов, настройка Office и операции с файлами.
use crate::{
    audio_wire::{sample_image_changed, sample_service},
    document_readers::{document_member, office_mail_text, office_slide_text, office_word},
    document_steps::{office_result, pdf_crops},
    document_worker::{document_reader, office_djvu},
    excel::sheet_text,
    file_outputs::{file_markdown, file_workflow},
    file_packages::{file_searchable, office_zip_copy},
    file_processing::{document_pages, document_parse, file_dispatch},
    gallery_inputs::with_image,
    mail_read::{mime_mail, outlook_mail},
    office_packages::{office_epub, office_slide_image},
    office_xml::{book_metadata, fb2_text, word_xml},
    packages::{check_package, fb2_entry},
    pdf_operations::{pdf_halves, pdf_photo, pdf_thumbnail},
    templates::merge_rows,
};
use pyo3::exceptions::{PyEOFError, PyException, PyKeyError, PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PyTuple};
type V<'py> = Bound<'py, PyAny>;
type D<'py> = Bound<'py, PyDict>;
type L<'py> = Bound<'py, PyList>;
type Pair<'py> = (V<'py>, V<'py>);
type Adapters<'py> = (V<'py>, V<'py>, V<'py>, V<'py>);

fn stream<'py>(data: &V<'py>) -> PyResult<V<'py>> {
    data.py().import("io")?.call_method1("BytesIO", (data,))
}

fn close<T>(file: &V<'_>, result: PyResult<T>) -> PyResult<T> {
    file.call_method0("close")?;
    result
}

fn invalid<T>(e: PyErr, error: &V<'_>) -> PyResult<T> {
    let py = error.py();
    if e.is_instance_of::<PyValueError>(py) {
        return Err(PyErr::from_value(error.call1((e.value(py).str()?,))?));
    }
    Err(e)
}

#[pyfunction]
fn document_pdf_pages<'py>(
    data: &V<'py>,
    reader: &V<'py>,
    probe: &V<'py>,
    limit: usize,
    settings: (Option<usize>, bool),
    error: &V<'py>,
    messages: (&str, &str),
) -> PyResult<L<'py>> {
    let (threshold, scans) = settings;
    let message = match document_pages(data, reader, probe, limit, threshold, scans) {
        Ok(Some(pages)) => return Ok(pages),
        Ok(None) => messages.1,
        Err(e) if e.is_instance_of::<PyException>(data.py()) => messages.0,
        Err(e) => return Err(e),
    };
    Err(PyErr::from_value(error.call1((message,))?))
}

#[pyfunction]
fn document_docx(
    data: &V<'_>,
    limit: usize,
    namespace: &str,
    error: &V<'_>,
    broken: &str,
) -> PyResult<String> {
    let py = data.py();
    let zip = py.import("zipfile")?;
    let xml = py.import("xml.etree.ElementTree")?;
    let parse = || -> PyResult<V> {
        let file = zip.call_method1("ZipFile", (stream(data)?,))?;
        let member = "word/document.xml".into_pyobject(py)?.into_any();
        let value = document_member(&file, &member, limit, error, broken)
            .and_then(|bytes| xml.call_method1("fromstring", (bytes,)));
        close(&file, value)
    };
    match parse() {
        Ok(root) => word_xml(&root, namespace),
        Err(e) if e.is_instance(py, error) => Err(e),
        Err(e)
            if e.is_instance_of::<PyKeyError>(py)
                || e.is_instance_of::<PyOSError>(py)
                || e.is_instance_of::<PyValueError>(py)
                || e.is_instance_of::<PyEOFError>(py)
                || e.is_instance(py, &zip.getattr("BadZipFile")?)
                || e.is_instance(py, &xml.getattr("ParseError")?) =>
        {
            Err(PyErr::from_value(error.call1((broken,))?))
        }
        Err(e) => Err(e),
    }
}

#[pyfunction]
fn read_office<'py>(ext: &V<'py>, raw: &V<'py>) -> PyResult<V<'py>> {
    ext.py()
        .import("office_tools")?
        .call_method1("extract", (ext, raw))
}

#[pyfunction]
fn document_extract_text<'py>(name: &V<'py>, data: &V<'py>) -> PyResult<V<'py>> {
    let py = data.py();
    let app = py.import("documents")?;
    document_extract(
        name,
        data,
        &app.getattr("SUFFIXES")?,
        (
            wrap_pyfunction!(read_office, py)?.into_any(),
            app.getattr("pdf_page_texts")?,
            app.getattr("_docx")?,
            app.getattr("_plain")?,
        ),
        app.getattr("TEXT_MAX_CHARS")?.extract()?,
        &app.getattr("DocumentError")?,
        (
            app.getattr("UNSUPPORTED")?.extract()?,
            app.getattr("BROKEN")?.extract()?,
            app.getattr("SCAN")?.extract()?,
            app.getattr("TOO_LONG")?.extract()?,
        ),
    )
}

#[pyfunction]
fn document_extract<'py>(
    name: &V<'py>,
    data: &V<'py>,
    supported: &V<'py>,
    handlers: Adapters<'py>,
    limit: usize,
    error: &V<'py>,
    messages: (&str, &str, &str, &str),
) -> PyResult<V<'py>> {
    let py = data.py();
    let suffix = py
        .import("pathlib")?
        .call_method1("PurePosixPath", (name.call_method0("lower")?,))?
        .getattr("suffix")?;
    let (unsupported, broken, scan, too_long) = messages;
    let suffix = suffix.extract::<&str>()?;
    let Some(reader) = document_reader(suffix, supported)? else {
        return Err(PyErr::from_value(error.call1((unsupported,))?));
    };
    if reader != "plain" {
        let worker = py.import("document_worker")?;
        if worker.call_method0("enabled")?.is_truthy()? {
            return worker.call_method1("run", ("text", PyList::new(py, [(name, data)])?));
        }
    }
    document_parse(
        reader,
        data,
        suffix,
        handlers,
        limit,
        error,
        (broken, scan, too_long),
    )
}

#[pyfunction]
fn office_package<'py>(
    data: &V<'py>,
    constructor: &V<'py>,
    limit: usize,
    error: &V<'py>,
) -> PyResult<V<'py>> {
    let file = constructor.call1((stream(data)?,))?;
    let result = file
        .call_method0("infolist")
        .and_then(|entries| check_package(&entries, limit));
    if let Err(e) = result {
        file.call_method0("close")?;
        return invalid(e, error);
    }
    Ok(file)
}

#[pyfunction]
fn office_book_data<'py>(
    data: &V<'py>,
    package: &V<'py>,
    limit: usize,
    error: &V<'py>,
) -> PyResult<V<'py>> {
    let file = package.call1((data,))?;
    let read = || -> PyResult<V<'py>> {
        let book = match fb2_entry(&file.call_method0("infolist")?, limit) {
            Ok(book) => book,
            Err(e) => return invalid(e, error),
        };
        file.call_method1("read", (book,))
    };
    close(&file, read())
}

#[pyfunction]
fn office_workbook_data<'py>(data: &V<'py>, package: &V<'py>) -> PyResult<Bound<'py, PyBytes>> {
    let file = package.call1((data,))?;
    close(&file, office_zip_copy(&file))
}

#[pyfunction]
fn office_mail<'py>(name: &V<'py>, data: &V<'py>, clean: &V<'py>) -> PyResult<(String, L<'py>)> {
    let py = data.py();
    if name
        .call_method0("lower")?
        .call_method1("endswith", (".msg",))?
        .is_truthy()?
    {
        let msg = py
            .import("olefile")?
            .call_method1("OleFileIO", (stream(data)?,))?;
        return close(&msg, outlook_mail(&msg, clean));
    }
    let opts = obj!(py,"policy"=>py.import("email.policy")?.getattr("default")?);
    let parser = py
        .import("email.parser")?
        .call_method("BytesParser", (), Some(&opts))?;
    mime_mail(&parser.call_method1("parsebytes", (data,))?, clean)
}

#[pyfunction]
fn office_source_text<'py>(
    suffix: &str,
    data: &V<'py>,
    readers: Adapters<'py>,
    error: &V<'py>,
) -> PyResult<String> {
    let (rows, mail, parse, package) = readers;
    let py = data.py();
    match suffix {
        ".xlsx" => sheet_text(
            &rows.call((data,), Some(&obj!(py,"all_sheets"=>true)))?,
            None,
        ),
        ".eml" | ".msg" => {
            let (text, files): (String, V) = mail.call1((suffix, data))?.extract()?;
            office_mail_text(&text, &files)
        }
        ".fb2" => fb2_text(&parse.call1((data,))?),
        _ => {
            let file = package.call1((data,))?;
            let result = if suffix == ".pptx" {
                office_slide_text(&file, false, &parse).map(|pages| pages.join("\n\n"))
            } else {
                office_epub(&file, &parse, false, error)
            };
            close(&file, result)
        }
    }
}

#[pyfunction]
fn office_book_metadata(
    suffix: &str,
    data: &V<'_>,
    package: &V<'_>,
    parse: &V<'_>,
    error: &V<'_>,
) -> PyResult<String> {
    if suffix == ".fb2" {
        return book_metadata(&parse.call1((data,))?, true);
    }
    let file = package.call1((data,))?;
    close(&file, office_epub(&file, parse, true, error))
}

#[pyfunction]
fn office_word_text(
    data: &V<'_>,
    detailed: bool,
    namespace: &str,
    parse: &V<'_>,
    package: &V<'_>,
) -> PyResult<String> {
    let file = package.call1((data,))?;
    close(&file, office_word(&file, detailed, namespace, parse))
}

#[pyfunction]
fn office_slide_picture<'py>(data: &V<'py>, error: &V<'py>) -> PyResult<Pair<'py>> {
    with_image(data, Some(&["PNG", "JPEG", "WEBP"]), |image| {
        let output = data.py().import("io")?.call_method0("BytesIO")?;
        let Some(size) = office_slide_image(image, &output)? else {
            return Err(PyErr::from_value(
                error.call1(("уменьшите иллюстрацию до 20 мегапикселей",))?,
            ));
        };
        Ok((output, size))
    })
}

#[pyfunction]
fn office_djvu_pdf<'py>(
    data: &V<'py>,
    layer: &V<'py>,
    ocr: &V<'py>,
    pdf: &V<'py>,
    error: &V<'py>,
) -> PyResult<V<'py>> {
    let text = layer.call_method1("decode", ("utf-8",))?;
    let reader = pdf.call_method1("PdfReader", (stream(data)?,))?;
    let flow = (
        ocr.getattr("SCALE")?.extract()?,
        ocr.getattr("FLOW_TOP")?.extract()?,
        ocr.getattr("FLOW_STEP")?.extract()?,
        ocr.getattr("FLOW_CHAR")?.extract()?,
    );
    let pages = match office_djvu(
        text.extract()?,
        reader.getattr("pages")?.len()?,
        &ocr.getattr("Page")?,
        flow,
    ) {
        Ok(pages) => pages,
        Err(e) => return invalid(e, error),
    };
    ocr.call_method(
        "build",
        (data, pages),
        Some(&obj!(data.py(),"output"=>pdf.call_method0("_Output")?)),
    )
}

#[pyfunction]
pub(super) fn office_preview_stage<'py>(
    directory: &V<'py>,
    data: &V<'py>,
    suffix: &str,
    settings: &str,
) -> PyResult<Pair<'py>> {
    let path = directory.call_method1("joinpath", (format!("source{suffix}"),))?;
    let profile = directory.call_method1("joinpath", ("profile",))?;
    let user = profile.call_method1("joinpath", ("user",))?;
    user.call_method("mkdir", (), Some(&obj!(data.py(),"parents"=>true)))?;
    user.call_method1("joinpath", ("registrymodifications.xcu",))?
        .call_method(
            "write_text",
            (settings,),
            Some(&obj!(data.py(),"encoding"=>"utf-8")),
        )?;
    path.call_method1("write_bytes", (data,))?;
    Ok((path, profile))
}

#[pyfunction]
#[pyo3(signature = (directory, suffix, opener, limit, error, empty_djvu=None))]
fn office_preview_result<'py>(
    directory: &V<'py>,
    suffix: &str,
    opener: &V<'py>,
    limit: usize,
    error: &V<'py>,
    empty_djvu: Option<&str>,
) -> PyResult<V<'py>> {
    if let Some(name) = empty_djvu {
        let output = directory.call_method1("joinpath", (name,))?;
        if output.call_method0("stat")?.getattr("st_size")?.eq(0)? {
            return Ok(PyBytes::new(directory.py(), b"\x0c").into_any());
        }
    }
    let path = directory.call_method1("joinpath", (format!("source{suffix}"),))?;
    let file = opener.call1((path,))?;
    let data = close(&file, file.call_method1("read", (limit.saturating_add(1),)))?;
    if !office_result(data.extract()?, suffix, limit) {
        return Err(PyErr::from_value(error.call0()?));
    }
    Ok(data)
}

#[pyfunction]
pub(super) fn pdf_crop_text<'py>(
    data: &V<'py>,
    boxes: Vec<(f64, f64, f64, f64)>,
    open: &V<'py>,
) -> PyResult<Vec<V<'py>>> {
    let pdf = open.call1((data,))?;
    let read = || pdf_crops(&pdf.get_item(0)?.call_method0("get_textpage")?, boxes);
    close(&pdf, read())
}

#[pyfunction]
pub(super) fn pdf_spread_images<'py>(
    data: &V<'py>,
    texts: &V<'py>,
    right_first: bool,
    size: &V<'py>,
    page: &V<'py>,
    flow: &V<'py>,
) -> PyResult<Vec<V<'py>>> {
    with_image(data, None, |bitmap| {
        let mut pages = Vec::with_capacity(2);
        for (image, text) in pdf_halves(bitmap, texts, right_first)? {
            let fields = obj!(data.py(),"image"=>image,"size"=>size,"lines"=>flow.call1((text,))?);
            pages.push(page.call((), Some(&fields))?);
        }
        Ok(pages)
    })
}

#[pyfunction]
fn pdf_merge_source<'py>(data: &V<'py>, output: &V<'py>, error: &V<'py>) -> PyResult<V<'py>> {
    let raw = data.extract::<&[u8]>()?;
    if !raw.starts_with(b"\x89PNG") && !raw.starts_with(b"\xff\xd8") {
        return Ok(data.clone());
    }
    with_image(data, Some(&["PNG", "JPEG"]), |img| {
        pdf_photo(img, &output.call0()?, error)
    })
}

#[pyfunction]
pub(super) fn pdf_thumbnail_data(data: &V<'_>, side: Option<bool>) -> PyResult<String> {
    with_image(data, None, |image| pdf_thumbnail(image, side))
}

#[pyfunction]
pub(super) fn file_merge_source<'py>(
    source: Pair<'py>,
    sheet: &V<'py>,
    plain: &V<'py>,
    office: &V<'py>,
    error: &V<'py>,
) -> PyResult<V<'py>> {
    let (name, data) = source;
    let py = data.py();
    if name
        .call_method0("lower")?
        .call_method1("endswith", ((".csv", ".tsv"),))?
        .is_truthy()?
    {
        let values = office.call_method1("text_rows", (plain.call1((data,))?,))?;
        match merge_rows(values.cast()?) {
            Ok(rows) => Ok(PyList::new(py, rows)?.into_any()),
            Err(e) => invalid(e, error),
        }
    } else {
        office
            .call_method("table", (data, sheet), Some(&obj!(py,"formatted"=>true)))?
            .get_item(1)
    }
}

#[pyfunction]
fn file_tool_operation<'py>(action: &str, files: &L<'py>, opts: &D<'py>) -> PyResult<V<'py>> {
    let app = files.py().import("file_tools")?;
    file_operation(
        action,
        files,
        opts,
        &app.getattr("office_preview")?.getattr("PAIRS")?,
        (
            app.getattr("documents")?,
            app.getattr("office")?,
            app.getattr("office_read")?,
            app.getattr("table_analysis")?,
        ),
        (
            app.getattr("merge")?,
            app.getattr("document_layout")?.getattr("fill")?,
            app.getattr("minutes")?.getattr("build")?,
            app.getattr("exports")?.getattr("text_docx")?,
        ),
        &app.getattr("collection")?,
        &app.getattr("download")?,
    )
}

#[pyfunction]
fn sample_face_graph<'py>(
    source: &V<'py>,
    target: &V<'py>,
    opts: &V<'py>,
    prefix: &str,
) -> PyResult<D<'py>> {
    let py = source.py();
    let app = py.import("sample_tools")?;
    let result = crate::creation::face_graph(
        source,
        target,
        opts,
        prefix,
        app.getattr("RESTORATION")?.cast()?,
    );
    crate::office_packages::checked(result, &app.getattr("documents")?.getattr("DocumentError")?)
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn file_operation<'py>(
    action: &str,
    files: &L<'py>,
    opts: &D<'py>,
    pairs: &V<'py>,
    readers: Adapters<'py>,
    writers: Adapters<'py>,
    collection: &V<'py>,
    download: &V<'py>,
) -> PyResult<V<'py>> {
    let py = files.py();
    let first = files.get_item(0)?;
    let (action, suffix, sheet) = file_workflow(action, &first.get_item(0)?, opts, pairs)?;
    let data = first.get_item(1)?;
    let error = readers.0.getattr("DocumentError")?;
    if action == "searchable" {
        let ocr = py.import("ocr_render")?;
        file_searchable(
            &suffix,
            &data,
            &ocr.getattr("pdf_page_count")?,
            ocr.getattr("PAGES_MAX")?.extract()?,
            &error,
        )?;
        return Ok(py.None().into_bound(py));
    }
    if action == "document" {
        let chat = py.import("chat_documents")?;
        let text = readers.0.call_method1("_plain", (data,))?;
        if file_markdown(
            &text,
            opts,
            chat.getattr("MAX_MARKDOWN")?.extract()?,
            &error,
        )? {
            return Ok(obj!(py,"markdown"=>text).into_any());
        }
        let bytes = chat.call_method1(
            "docx_bytes",
            (text, opts.call_method1("get", ("title", ""))?),
        )?;
        return download.call1(("document.docx", bytes));
    }
    let result = file_dispatch(
        (&action, &suffix, sheet),
        files,
        opts,
        readers,
        writers,
        collection,
    )?;
    match result.cast::<PyTuple>() {
        Ok(pair) => download.call1(pair),
        Err(_) => Ok(result),
    }
}

#[pyfunction]
fn sample_checked_service<'py>(
    kind: &str,
    env: &V<'py>,
    external: &V<'py>,
    http: &V<'py>,
    error: &V<'py>,
) -> PyResult<(V<'py>, D<'py>)> {
    let py = env.py();
    let denied = || {
        http.call1((
            403,
            obj!(py,"code"=>"internal","message"=>"Нужен разрешённый внутренний адрес HTTPS"),
        ))
        .map(PyErr::from_value)
    };
    let (base, opts) = match sample_service(kind, env) {
        Ok(value) => value,
        Err(e) if e.is_instance_of::<PyValueError>(py) => return Err(denied()?),
        Err(e) => return Err(e),
    };
    if !base.is_truthy()? {
        return Err(PyErr::from_value(
            error.call1(("Внутренний сервис не настроен",))?,
        ));
    }
    if external.call1((&base,))?.is_truthy()? {
        return Err(denied()?);
    }
    Ok((base, opts))
}

#[pyfunction]
fn sample_checked_image<'py>(
    data: &V<'py>,
    original: &V<'py>,
    normalize: &V<'py>,
    difference: &V<'py>,
    error: &V<'py>,
) -> PyResult<V<'py>> {
    let raw = normalize.call((data,), Some(&obj!(data.py(),"fit"=>false)))?;
    with_image(&raw, None, |out| {
        with_image(original, None, |target| {
            if !sample_image_changed(out, target, difference)? {
                return Err(PyErr::from_value(
                    error.call1(("Изменённое изображение не получено",))?,
                ));
            }
            Ok(())
        })
    })?;
    Ok(raw)
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(document_pdf_pages, m)?)?;
    m.add_function(wrap_pyfunction!(document_docx, m)?)?;
    m.add_function(wrap_pyfunction!(document_extract, m)?)?;
    m.add_function(wrap_pyfunction!(document_extract_text, m)?)?;
    m.add_function(wrap_pyfunction!(office_package, m)?)?;
    m.add_function(wrap_pyfunction!(office_book_data, m)?)?;
    m.add_function(wrap_pyfunction!(office_workbook_data, m)?)?;
    m.add_function(wrap_pyfunction!(office_mail, m)?)?;
    m.add_function(wrap_pyfunction!(office_source_text, m)?)?;
    m.add_function(wrap_pyfunction!(office_book_metadata, m)?)?;
    m.add_function(wrap_pyfunction!(office_word_text, m)?)?;
    m.add_function(wrap_pyfunction!(office_slide_picture, m)?)?;
    m.add_function(wrap_pyfunction!(office_djvu_pdf, m)?)?;
    m.add_function(wrap_pyfunction!(office_preview_stage, m)?)?;
    m.add_function(wrap_pyfunction!(office_preview_result, m)?)?;
    m.add_function(wrap_pyfunction!(pdf_crop_text, m)?)?;
    m.add_function(wrap_pyfunction!(pdf_spread_images, m)?)?;
    m.add_function(wrap_pyfunction!(pdf_merge_source, m)?)?;
    m.add_function(wrap_pyfunction!(pdf_thumbnail_data, m)?)?;
    m.add_function(wrap_pyfunction!(file_merge_source, m)?)?;
    m.add_function(wrap_pyfunction!(file_operation, m)?)?;
    m.add_function(wrap_pyfunction!(file_tool_operation, m)?)?;
    m.add_function(wrap_pyfunction!(sample_face_graph, m)?)?;
    m.add_function(wrap_pyfunction!(sample_checked_service, m)?)?;
    m.add_function(wrap_pyfunction!(sample_checked_image, m)?)?;
    Ok(())
}
