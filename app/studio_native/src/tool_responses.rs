//! Отбор пользовательских руководств и сообщения MCP для загруженных файлов.
use crate::agent_json::json_decode;
use crate::binary::base64_text;
use crate::file_api::{file_arguments, file_rpc};
use crate::prompt_rules::guide_name;
use crate::turn::json;
use pyo3::exceptions::{PyIndexError, PyRecursionError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub(super) fn guide_resources<'py>(
    items: &Value<'py>,
    mime: &str,
    limit: isize,
) -> PyResult<Vec<Dict<'py>>> {
    let mut result = Vec::new();
    for row in items.try_iter()? {
        let item = row?.cast_into::<PyDict>()?;
        let Some(annotations) = item
            .get_item("annotations")?
            .and_then(|v| v.cast_into::<PyDict>().ok())
        else {
            continue;
        };
        let Some(audience) = annotations
            .get_item("audience")?
            .and_then(|v| v.cast_into::<PyList>().ok())
        else {
            continue;
        };
        if item.call_method1("get", ("mimeType",))?.eq(mime)? && audience.contains("user")? {
            result.push(obj!(items.py(),"uri"=>item.as_any().get_item("uri")?,"name"=>guide_name(&item,limit)?));
        }
    }
    Ok(result)
}

fn error<'py>(
    py: Python<'py>,
    id: Option<&Value<'py>>,
    code: i32,
    message: &str,
) -> PyResult<Dict<'py>> {
    Ok(obj!(py,"jsonrpc"=>"2.0","id"=>id,"error"=>obj!(py,"code"=>code,"message"=>message)))
}

#[pyfunction]
pub(super) fn file_rpc_input<'py>(
    raw: &Value<'py>,
    protocol: &str,
    prompts: &Dict<'py>,
    catalog: &Value<'py>,
) -> PyResult<Value<'py>> {
    let py = raw.py();
    match json_decode(raw) {
        Ok(request) => file_rpc(&request, protocol, prompts, catalog),
        Err(e)
            if e.is_instance_of::<PyValueError>(py) || e.is_instance_of::<PyRecursionError>(py) =>
        {
            Ok(error(py, None, -32700, "Invalid JSON")?.into_any())
        }
        Err(e) => Err(e),
    }
}

#[pyfunction]
pub(super) fn file_rpc_invocation<'py>(
    name: &str,
    args: &Value<'py>,
    operations: &Dict<'py>,
    pdf: &Dict<'py>,
    maximum: usize,
    clean_name: &Value<'py>,
    pdf_options: &Value<'py>,
) -> PyResult<Value<'py>> {
    let (files, options) = file_arguments(name, args, operations, pdf, maximum, clean_name)?;
    let py = args.py();
    if let Some(operation) = pdf.get_item(name)? {
        let params = pdf_options
            .call_method1("model_validate", (options,))?
            .call_method0("model_dump")?;
        Ok((true, operation, files, params)
            .into_pyobject(py)?
            .into_any())
    } else {
        Ok((false, operations.as_any().get_item(name)?, files, options)
            .into_pyobject(py)?
            .into_any())
    }
}

#[pyfunction]
pub(super) fn file_rpc_download<'py>(
    disposition: &str,
    data: &Value<'py>,
    unquote: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = data.py();
    let invalid = || PyIndexError::new_err("filename");
    let name = if disposition.contains("filename*=") {
        let (_, part) = disposition
            .split_once("filename*=UTF-8''")
            .ok_or_else(invalid)?;
        unquote.call1((part,))?
    } else {
        let (_, part) = disposition.split_once("filename=\"").ok_or_else(invalid)?;
        let name = part.split_once('"').map_or(part, |(name, _)| name);
        PyString::new(py, name).into_any()
    };
    let file = obj!(py,"name"=>name,"data"=>base64_text(data)?);
    Ok(obj!(py,"files"=>vec![file]))
}

#[pyfunction]
pub(super) fn file_rpc_result<'py>(
    ident: &Value<'py>,
    value: &Value<'py>,
    failed: bool,
    invalid: bool,
) -> PyResult<Dict<'py>> {
    let py = ident.py();
    if invalid {
        return error(py, Some(ident), -32602, "Invalid tool or file arguments");
    }
    let text = if failed {
        PyString::new(py, "Studio could not process these files.").into_any()
    } else {
        json(value)?
    };
    let result = PyDict::new(py);
    if failed {
        result.set_item("isError", true)?;
    }
    result.set_item("content", vec![obj!(py,"type"=>"text","text"=>text)])?;
    Ok(obj!(py,"jsonrpc"=>"2.0","id"=>ident,"result"=>result))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(guide_resources, m)?)?;
    m.add_function(wrap_pyfunction!(file_rpc_input, m)?)?;
    m.add_function(wrap_pyfunction!(file_rpc_invocation, m)?)?;
    m.add_function(wrap_pyfunction!(file_rpc_download, m)?)?;
    m.add_function(wrap_pyfunction!(file_rpc_result, m)?)?;
    Ok(())
}
