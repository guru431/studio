//! Локальный файловый MCP: ограничение тела, проверка сессии, выбор обработчика
//! и преобразование его результата в JSON-RPC без выдачи исходного исключения.
use super::{Task, Value};
use crate::file_conversion_flow::{file_rpc_access, file_rpc_failure, file_rpc_request};
use crate::tool_responses::{file_rpc_download, file_rpc_invocation, file_rpc_result};
use pyo3::exceptions::{PyKeyError, PyRecursionError, PyTypeError, PyValueError};
use pyo3::prelude::*;

#[pyfunction]
fn file_rpc_call(request: Value, name: String, args: Value) -> Task {
    Task::new(move |io| async move {
        let result = io
            .wait(|py| {
                let app = py.import("aitools_api")?;
                let docs = py.import("documents")?;
                let invocation = file_rpc_invocation(
                    &name,
                    args.bind(py),
                    app.getattr("FILES")?.cast()?,
                    app.getattr("PDF")?.cast()?,
                    docs.getattr("DOC_MAX")?.extract()?,
                    &docs.getattr("clean_name")?,
                    &app.getattr("PdfOptions")?,
                )?;
                let operation = invocation.get_item(1)?;
                let files = invocation.get_item(2)?;
                let options = invocation.get_item(3)?;
                if invocation.get_item(0)?.is_truthy()? {
                    py.import("pdf_tools")?.call_method(
                        "execute_pdf",
                        (operation, request, files),
                        Some(options.cast()?),
                    )
                } else {
                    py.import("file_tools")?
                        .call_method1("execute_files", (operation, request, files, options))
                }
            })
            .await?;
        Python::attach(|py| {
            let app = py.import("aitools_api")?;
            let response = result.bind(py);
            if response.is_instance(&app.getattr("Response")?)? {
                let header = response
                    .getattr("headers")?
                    .get_item("content-disposition")?;
                let output = file_rpc_download(
                    header.extract()?,
                    &response.getattr("body")?,
                    &app.getattr("unquote")?,
                )?;
                return Ok(output.into_any().unbind());
            }
            Ok(result)
        })
    })
}

#[pyfunction]
pub(crate) fn file_rpc_handle(
    request: Value,
    enabled: Value,
    origin: String,
    expected: String,
) -> Task {
    Task::new(move |io| async move {
        let raw = io
            .wait(|py| {
                if let Some(code) = file_rpc_access(enabled.bind(py), &origin, &expected)? {
                    return Err(PyErr::from_value(
                        py.import("aitools_api")?
                            .call_method1("HTTPException", (code,))?,
                    ));
                }
                py.import("forms")?
                    .call_method1("read_body", (&request, 30 << 20))
            })
            .await?;
        let (response, invocation) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("aitools_api")?;
            let recheck = py.import("auth")?.getattr("recheck")?;
            recheck.call1((&request,))?;
            let (response, call) = file_rpc_request(
                raw.bind(py),
                app.getattr("PROTOCOL")?.extract()?,
                app.getattr("PROMPTS")?.cast()?,
                &app.getattr("catalog")?,
                request.bind(py),
                &recheck,
                &app.getattr("Response")?,
            )?;
            let call = call
                .map(|v| v.extract::<(Value, Value, Value)>())
                .transpose()?;
            Ok((response.unbind(), call))
        })?;
        let Some((id, name, arguments)) = invocation else {
            return Ok(response);
        };
        let result = io
            .wait(|py| {
                py.import("aitools_api")?
                    .call_method1("call", (&request, name, arguments))
            })
            .await;
        Python::attach(|py| {
            let id = id.bind(py);
            let response = match result {
                Ok(value) => file_rpc_result(id, value.bind(py), false, false)?,
                Err(e)
                    if e.is_instance_of::<PyValueError>(py)
                        || e.is_instance_of::<PyKeyError>(py)
                        || e.is_instance_of::<PyTypeError>(py)
                        || e.is_instance_of::<PyRecursionError>(py) =>
                {
                    return Ok(file_rpc_result(id, &py.None().into_bound(py), false, true)?
                        .into_any()
                        .unbind());
                }
                Err(e)
                    if e.matches(py, &py.import("aitools_api")?.getattr("HTTPException")?)? =>
                {
                    file_rpc_failure(id, e.value(py))?.ok_or(e)?
                }
                Err(e) => return Err(e),
            };
            py.import("auth")?.call_method1("recheck", (request,))?;
            Ok(response.into_any().unbind())
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(file_rpc_call, m)?)?;
    m.add_function(wrap_pyfunction!(file_rpc_handle, m)?)
}
