//! Протокол обработчика без файловых путей. Чтение из канала и запись
//! выполняет сервер. Передаём двоичные данные отдельно от заголовка.
use crate::agent_json::{default_json, json_decode};
use crate::analysis::{report_rows, report_settings, table_report};
use crate::delimited::object_rows;
use crate::document_input::djvu_pages;
use crate::document_steps::document_environment;
use crate::layout::pdf_flow;
use crate::office_pipeline::{document_packet, document_reply};
use crate::text::space;
use pyo3::exceptions::{PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyInt, PyList, PyString, PyTuple};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Tuple<'py> = Bound<'py, PyTuple>;

#[pyfunction]
fn document_run<'py>(
    kind: &str,
    files: &Value<'py>,
    args: &Value<'py>,
    script: &Value<'py>,
    slots: &Value<'py>,
) -> PyResult<Value<'py>> {
    let py = files.py();
    let docs = py.import("documents")?;
    let error = docs.getattr("DocumentError")?;
    let response = py.import("starlette.responses")?.getattr("Response")?;
    let process = py.import("subprocess")?;
    let os = py.import("os")?;
    if !slots.call_method1("acquire", (false,))?.is_truthy()? {
        return Err(PyErr::from_value(
            error.call1(("Подождите, пока завершится обработка документа", 429))?,
        ));
    }
    let result = (|| {
        let payload = document_packet(kind, args, files.extract()?)?;
        let run = || {
            let tmp = py.import("tempfile")?.call_method(
                "TemporaryDirectory",
                (),
                Some(&obj!(py, "prefix"=>"studio-document-")),
            )?;
            let output = (|| -> PyResult<Value<'py>> {
                let work = tmp.getattr("name")?;
                let env = document_environment(
                    os.getattr("defpath")?.extract()?,
                    work.extract()?,
                    &os.getattr("environ")?,
                )?;
                let argv = PyList::new(
                    py,
                    [py.import("sys")?.getattr("executable")?, script.clone()],
                )?;
                let options = obj!(py, "input"=>payload, "timeout"=>35, "stdout"=>process.getattr("PIPE")?,
                    "stderr"=>process.getattr("DEVNULL")?, "cwd"=>work, "env"=>env, "check"=>true);
                process
                    .call_method("run", (argv,), Some(&options))?
                    .getattr("stdout")
            })();
            tmp.call_method0("cleanup")?;
            document_reply(output?.cast()?)
        };
        match run() {
            Err(e)
                if e.is_instance_of::<PyOSError>(py)
                    || e.is_instance_of::<PyValueError>(py)
                    || e.is_instance(py, &process.getattr("SubprocessError")?) =>
            {
                Err(PyErr::from_value(error.call1((docs.getattr("BROKEN")?,))?))
            }
            other => other,
        }
    })();
    slots.call_method0("release")?;
    let (mode, value, data) = result?;
    document_job_value(mode.extract()?, &value, &data, &response, &error)
}

#[pyfunction]
pub(super) fn document_job_input<'py>(
    header: &Value<'py>,
    read: &Value<'py>,
) -> PyResult<(String, Tuple<'py>)> {
    let py = header.py();
    let meta = json_decode(header)?.cast_into::<PyList>()?;
    if meta.len() != 3 {
        return Err(PyValueError::new_err("document header"));
    }
    let kind = meta.get_item(0)?.extract::<String>()?;
    let args = meta.get_item(1)?.cast_into::<PyList>()?;
    let files = PyList::empty(py);
    for entry in meta.get_item(2)?.try_iter()? {
        let entry = entry?;
        let size = entry.get_item(1)?.extract::<usize>()?;
        files.append((entry.get_item(0)?, read.call1((size,))?))?;
    }
    let params = match kind.as_str() {
        "text" => files.get_item(0)?.cast_into::<PyTuple>()?,
        "kb_pdf" | "fb2" | "pdf_scan_pages" | "pdf_layer_pages" => {
            PyTuple::new(py, [files.get_item(0)?.get_item(1)?])?
        }
        "files" => PyTuple::new(py, [args.get_item(0)?, files.into_any(), args.get_item(1)?])?,
        "pdf" => {
            args.get_item(0)?;
            args.insert(1, files)?;
            args.to_tuple()
        }
        _ => return Err(PyValueError::new_err(())),
    };
    Ok((kind, params))
}

#[pyfunction]
pub(super) fn document_job_output<'py>(
    kind: &str,
    result: &Value<'py>,
    response: &Value<'py>,
) -> PyResult<(Vec<u8>, Value<'py>)> {
    let py = result.py();
    let empty = PyBytes::new(py, b"").into_any();
    let (mode, value, data) = match kind {
        "error" => (
            "error",
            PyList::new(py, [result.str()?.into_any(), result.getattr("status")?])?.into_any(),
            empty,
        ),
        "fb2" => ("bytes", py.None().into_bound(py), result.clone()),
        "files" if result.is_instance(response)? => {
            let headers = py
                .get_type::<PyDict>()
                .call1((result.getattr("headers")?,))?;
            ("download", headers, result.getattr("body")?)
        }
        "pdf" if result.is_instance_of::<PyTuple>() => {
            if result.len()? != 2 {
                return Err(PyValueError::new_err("pdf"));
            }
            ("pdf", result.get_item(1)?, result.get_item(0)?)
        }
        _ => ("json", result.clone(), empty),
    };
    let mut line = default_json((mode, value).into_pyobject(py)?.as_any())?
        .extract::<String>()?
        .into_bytes();
    line.push(b'\n');
    Ok((line, data))
}

#[pyfunction]
fn document_job_value<'py>(
    mode: &str,
    value: &Value<'py>,
    data: &Value<'py>,
    response: &Value<'py>,
    error: &Value<'py>,
) -> PyResult<Value<'py>> {
    let py = value.py();
    match mode {
        "error" => Err(PyErr::from_value(
            error.call1(value.cast::<PyList>()?.to_tuple())?,
        )),
        "download" => response.call((data,), Some(&obj!(py,"headers"=>value))),
        "pdf" => Ok((data, value).into_pyobject(py)?.into_any()),
        "bytes" => Ok(data.clone()),
        _ => Ok(value.clone()),
    }
}

#[pyfunction]
pub(super) fn document_reader(
    suffix: &str,
    supported: &Value<'_>,
) -> PyResult<Option<&'static str>> {
    if !supported.contains(suffix)? {
        return Ok(None);
    }
    Ok(Some(match suffix {
        ".pdf" => "pdf",
        ".docx" => "docx",
        ".xlsx" | ".pptx" | ".epub" | ".fb2" | ".eml" | ".msg" => "office",
        _ => "plain",
    }))
}

#[pyfunction]
pub(crate) fn document_pdf_text(pages: &Value<'_>) -> PyResult<String> {
    let mut text = String::new();
    for page in pages.try_iter()? {
        let page = page?;
        if page.is_truthy()? {
            if !text.is_empty() {
                text.push_str("\n\n")
            }
            text.push_str(page.extract()?);
        }
    }
    Ok(text)
}

#[pyfunction]
pub(crate) fn document_zip_entry<'py>(
    archive: &Value<'py>,
    member: &Value<'py>,
    limit: usize,
) -> PyResult<Option<Value<'py>>> {
    let info = if member.is_instance_of::<PyString>() {
        archive.call_method1("getinfo", (member,))?
    } else {
        member.clone()
    };
    if info.getattr("file_size")?.gt(limit)? {
        return Ok(None);
    }
    let method = info.getattr("compress_type")?;
    // ZIP_STORED или ZIP_DEFLATED. Остальные методы не используются сервером.
    Ok((method.eq(0)? || method.eq(8)?).then_some(info))
}

#[pyfunction]
pub(super) fn office_djvu<'py>(
    text: &str,
    count: usize,
    page: &Value<'py>,
    flow: (f64, f64, f64, f64),
) -> PyResult<Vec<Value<'py>>> {
    let (scale, top, step, width) = flow;
    djvu_pages(text, count)?
        .into_iter()
        .enumerate()
        .map(|(i, part)| {
            let args = obj!(page.py(),"index"=>i,"lines"=>pdf_flow(part,scale,top,step,width));
            page.call((), Some(&args))
        })
        .collect()
}

#[pyfunction]
pub(super) fn office_reader(
    name: &Value<'_>,
    opts: &Dict<'_>,
    error: &Value<'_>,
) -> PyResult<(String, Option<usize>)> {
    let lower = name.call_method0("lower")?;
    let lower = lower.extract::<&str>()?;
    let suffix = format!(".{}", lower.rsplit('.').next().unwrap_or_default());
    if matches!(suffix.as_str(), ".xlsx" | ".csv" | ".tsv") {
        if let Some(first) = opts.get_item("first_rows")? {
            if first.is_truthy()? {
                let limit = opts.py().get_type::<PyInt>().call1((first,))?;
                if limit.lt(1)? || limit.gt(10000)? {
                    return Err(PyErr::from_value(
                        error.call1(("укажите от 1 до 10 000 строк",))?,
                    ));
                }
                return Ok((suffix, Some(limit.extract()?)));
            }
        }
    }
    Ok((suffix, None))
}

#[pyfunction]
pub(super) fn table_objects<'py>(
    text: &Value<'py>,
    delimiter: &Value<'py>,
    maximum: usize,
) -> PyResult<Option<List<'py>>> {
    let py = text.py();
    if !text
        .extract::<&str>()?
        .trim_start_matches(space)
        .starts_with('[')
        || delimiter.is_truthy()?
    {
        return Ok(None);
    }
    let items = match json_decode(text) {
        Err(e) if e.is_instance_of::<PyValueError>(py) => {
            return Err(PyValueError::new_err("проверьте массив JSON"));
        }
        other => other?,
    };
    object_rows(py, &items, maximum).map(Some)
}

#[pyfunction]
pub(super) fn table_output<'py>(
    values: &Value<'py>,
    workbook: bool,
    opts: &Dict<'py>,
    inspect: bool,
    maximum: usize,
    number: &Value<'py>,
) -> PyResult<(Dict<'py>, Option<Dict<'py>>)> {
    let data = if workbook {
        let rows = PyList::empty(values.py());
        for item in values.try_iter()? {
            rows.append(item?.get_item(2)?)?;
        }
        rows
    } else {
        values.clone().cast_into::<PyList>()?
    };
    let (columns, rows) = report_rows(&data, workbook, maximum)?;
    let (summary, rows, chart, first_value) =
        table_report(columns, &rows, opts, inspect, maximum, number)?;
    let Some(rows) = rows else {
        return Ok((summary, None));
    };
    let settings = report_settings(opts, &summary)?;
    // В отчёте без фильтров строки могут ссылаться на вход. Заголовок вставляем в копию.
    let report = rows.get_slice(0, rows.len());
    report.insert(0, summary.as_any().get_item("columns")?)?;
    let options = obj!(values.py(),"rows"=>report,"chart"=>chart,"first_value"=>first_value,"title"=>"Результат","settings"=>settings);
    Ok((summary, Some(options)))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(document_run, m)?)?;
    m.add_function(wrap_pyfunction!(document_job_input, m)?)?;
    m.add_function(wrap_pyfunction!(document_job_output, m)?)?;
    m.add_function(wrap_pyfunction!(document_job_value, m)?)?;
    m.add_function(wrap_pyfunction!(document_reader, m)?)?;
    m.add_function(wrap_pyfunction!(document_pdf_text, m)?)?;
    m.add_function(wrap_pyfunction!(document_zip_entry, m)?)?;
    m.add_function(wrap_pyfunction!(office_djvu, m)?)?;
    m.add_function(wrap_pyfunction!(office_reader, m)?)?;
    m.add_function(wrap_pyfunction!(table_objects, m)?)?;
    m.add_function(wrap_pyfunction!(table_output, m)?)?;
    Ok(())
}
