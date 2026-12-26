//! Сообщения файлового MCP, форматы коллекций и проверка ответов изолированных обработчиков.
use crate::schema::{at, is, string};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyInt, PyList, PyString};
use std::collections::HashSet;

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type Files<'py> = Vec<(String, Bound<'py, PyBytes>)>;

fn invalid() -> PyErr {
    PyValueError::new_err(())
}

#[pyfunction]
pub fn file_catalog<'py>(
    files: &Dict<'py>,
    pdf: &Dict<'py>,
    schema: &Dict<'py>,
) -> PyResult<Vec<Dict<'py>>> {
    let py = files.py();
    let mut tools = Vec::new();
    for (name, _) in files.iter().chain(pdf.iter()) {
        let options = if pdf.contains(&name)? {
            schema.clone()
        } else {
            obj!(py,"type"=>"object")
        };
        let props = obj!(py, "name"=>obj!(py,"type"=>"string"),"data"=>obj!(py,"type"=>"string","contentEncoding"=>"base64"));
        let item = obj!(py,"type"=>"object","properties"=>props,"required"=>vec!["name","data"]);
        let inputs = obj!(py,"type"=>"array","minItems"=>1,"maxItems"=>50,"items"=>item);
        let attrs = obj!(py,"files"=>inputs,"options"=>options);
        let input = obj!(py,"type"=>"object","properties"=>attrs,"required"=>vec!["files"],"additionalProperties"=>false);
        let words = name.extract::<&str>()?.replace('_', " ");
        let description = format!(
            "Studio {words}. Send files as base64 in order and Studio form parameters as options. Never send local paths."
        );
        tools.push(obj!(py,"name"=>name,"description"=>description,"inputSchema"=>input));
    }
    Ok(tools)
}

fn filename(name: &Value<'_>, clean: &Value<'_>) -> PyResult<String> {
    let s = name.extract::<&str>().map_err(|_| invalid())?;
    if s.is_empty() || s.contains(['/', '\\']) || !clean.call1((name,))?.eq(name)? {
        return Err(invalid());
    }
    Ok(s.to_owned())
}

#[pyfunction]
pub fn file_arguments<'py>(
    name: &str,
    args: &Value<'py>,
    operations: &Dict<'py>,
    pdf: &Dict<'py>,
    maximum: usize,
    clean_name: &Value<'py>,
) -> PyResult<(Files<'py>, Dict<'py>)> {
    let py = args.py();
    let args = args.cast::<PyDict>().map_err(|_| invalid())?;
    if !operations.contains(name)? && !pdf.contains(name)?
        || args
            .iter()
            .any(|(k, _)| !matches!(k.extract::<&str>(), Ok("files" | "options")))
    {
        return Err(invalid());
    }
    let inputs = args
        .as_any()
        .get_item("files")?
        .cast_into::<PyList>()
        .map_err(|_| invalid())?;
    let options = args
        .get_item("options")?
        .map(|v| v.cast_into::<PyDict>())
        .transpose()
        .map_err(|_| invalid())?
        .unwrap_or_else(|| PyDict::new(py));
    let limit = if matches!(name, "pack_archive" | "create_pptx" | "pdf_merge") {
        50
    } else {
        2
    };
    if !(1..=limit).contains(&inputs.len()) {
        return Err(invalid());
    }
    let mut size = py
        .import("json")?
        .call_method1("dumps", (&options,))?
        .len()?;
    let decode = py.import("base64")?.getattr("b64decode")?;
    let strict = obj!(py,"validate"=>true);
    let mut files = Vec::new();
    for item in inputs.iter() {
        let name = item.get_item("name")?;
        if name.len()? > 180 {
            return Err(invalid());
        }
        let name = filename(&name, clean_name)?;
        let data = decode
            .call((item.get_item("data")?,), Some(&strict))?
            .cast_into::<PyBytes>()?;
        size = size.saturating_add(data.as_bytes().len());
        if size > maximum {
            return Err(invalid());
        }
        files.push((name, data));
    }
    Ok((files, options))
}

// None — уведомление, пара (id, params) — вызов инструмента, словарь — готовый ответ.
#[pyfunction]
pub fn file_rpc<'py>(
    rpc: &Value<'py>,
    protocol: &str,
    prompts: &Dict<'py>,
    catalog: &Value<'py>,
) -> PyResult<Value<'py>> {
    let py = rpc.py();
    let error = |id: Option<&Value<'py>>, code: i32, message: &str| -> PyResult<Value<'py>> {
        Ok(
            obj!(py,"jsonrpc"=>"2.0","id"=>id,"error"=>obj!(py,"code"=>code,"message"=>message))
                .into_any(),
        )
    };
    let ident = at(rpc, &["id"]);
    let method = at(rpc, &["method"]).and_then(string);
    if !is(rpc, &["jsonrpc"], "2.0")
        || method.is_none()
        || ident.as_ref().is_some_and(|id| {
            !id.is_exact_instance_of::<PyString>() && !id.is_exact_instance_of::<PyInt>()
        })
    {
        return error(None, -32600, "Invalid request");
    }
    let Some(ident) = ident else {
        return Ok(py.None().into_bound(py));
    };
    let params = at(rpc, &["params"]).unwrap_or_else(|| PyDict::new(py).into_any());
    if !params.is_instance_of::<PyDict>() {
        return error(Some(&ident), -32602, "Invalid params");
    }
    let result = match method.as_deref() {
        Some("initialize") => {
            let server = obj!(py,"name"=>"studio-files","version"=>"1.0");
            let capabilities = obj!(py,"tools"=>PyDict::new(py),"prompts"=>PyDict::new(py));
            obj!(py,"protocolVersion"=>protocol,"serverInfo"=>server,"capabilities"=>capabilities)
        }
        Some("ping") => PyDict::new(py),
        Some("tools/list") => {
            obj!(py,"tools"=>catalog.call0()?.try_iter()?.collect::<PyResult<Vec<_>>>()?)
        }
        Some("prompts/list") => {
            let mut list = Vec::new();
            for (name, description) in prompts.iter() {
                list.push(obj!(py,"name"=>name,"description"=>description));
            }
            obj!(py,"prompts"=>list)
        }
        Some("prompts/get") => {
            let Some(name) = at(&params, &["name"]).and_then(string) else {
                return error(Some(&ident), -32601, "Method not found");
            };
            let Some(text) = prompts.get_item(name)? else {
                return error(Some(&ident), -32601, "Method not found");
            };
            let content = obj!(py,"type"=>"text","text"=>text);
            obj!(py,"messages"=>vec![obj!(py,"role"=>"user","content"=>content)])
        }
        Some("tools/call") => return (ident, params).into_bound_py_any(py),
        _ => return error(Some(&ident), -32601, "Method not found"),
    };
    Ok(obj!(py,"jsonrpc"=>"2.0","id"=>ident,"result"=>result).into_any())
}

#[pyfunction]
pub fn python_inputs<'py>(
    files: &Value<'py>,
    clean_name: &Value<'py>,
) -> PyResult<(Value<'py>, Bound<'py, PyList>)> {
    let py = files.py();
    let last = files.len()?.checked_sub(1).ok_or_else(invalid)?;
    let entry = files.get_item(last)?;
    let code = entry.get_item(1)?;
    if !entry.get_item(0)?.eq("main.py")? || !(1..=256 << 10).contains(&code.len()?) {
        return Err(invalid());
    }
    let encode = py.import("base64")?.getattr("b64encode")?;
    let mut seen = HashSet::new();
    let inputs = PyList::empty(py);
    for item in files.try_iter()?.take(last) {
        let item = item?;
        let name = filename(&item.get_item(0)?, clean_name)?;
        if matches!(name.as_str(), "." | "..") || !seen.insert(name.clone()) {
            return Err(invalid());
        }
        let data = encode.call1((item.get_item(1)?,))?.call_method0("decode")?;
        inputs.append(PyList::new(
            py,
            [PyString::new(py, &name).into_any(), data],
        )?)?;
    }
    Ok((code, inputs))
}

#[pyfunction]
pub fn python_result<'py>(
    data: &Value<'py>,
    clean_name: &Value<'py>,
) -> PyResult<(Files<'py>, String)> {
    let py = data.py();
    let data = data.cast::<PyList>().map_err(|_| invalid())?;
    if data.len() != 4 {
        return Err(invalid());
    }
    let status = data.get_item(0)?;
    let stdout = data.get_item(1)?;
    let stderr = data.get_item(2)?;
    let outputs = data
        .get_item(3)?
        .cast_into::<PyList>()
        .map_err(|_| invalid())?;
    if !status.is_exact_instance_of::<PyInt>()
        || !stdout.is_instance_of::<PyString>()
        || !stderr.is_instance_of::<PyString>()
        || outputs.len() > 50
    {
        return Err(invalid());
    }
    let decode = py.import("base64")?.getattr("b64decode")?;
    let strict = obj!(py,"validate"=>true);
    let mut result = Vec::new();
    for pair in outputs.iter() {
        let pair = pair.cast::<PyList>().map_err(|_| invalid())?;
        if pair.len() != 2 {
            return Err(invalid());
        }
        let name = filename(&pair.get_item(0)?, clean_name)?;
        let raw = decode
            .call((pair.get_item(1)?,), Some(&strict))?
            .cast_into::<PyBytes>()?;
        result.push((name, raw));
    }
    let log = |value: &Value<'_>| -> PyResult<String> {
        Ok(value.extract::<&str>()?.chars().take(65536).collect())
    };
    Ok((
        result,
        format!(
            "exit {}\nstdout\n{}\nstderr\n{}",
            status.str()?,
            log(&stdout)?,
            log(&stderr)?
        ),
    ))
}

#[pyfunction]
pub fn file_collection<'py>(files: &Value<'py>, text: &str, maximum: usize) -> PyResult<Dict<'py>> {
    let py = files.py();
    let mut entries = Vec::new();
    let mut remaining = maximum;
    for item in files.try_iter()? {
        let item = item?;
        let raw = item.get_item(1)?;
        remaining = remaining
            .checked_sub(raw.len()?)
            .ok_or_else(|| PyValueError::new_err("распакованные файлы занимают больше 20 МиБ"))?;
        entries.push((item.get_item(0)?, raw));
    }
    let encode = py.import("base64")?.getattr("b64encode")?;
    let mut output = Vec::new();
    for (name, raw) in entries {
        let data = encode.call1((raw,))?.call_method0("decode")?;
        output.push(obj!(py,"name"=>name,"data"=>data));
    }
    Ok(obj!(py,"text"=>text,"files"=>output))
}

#[pyfunction]
pub fn face_job(job: &Value<'_>) -> PyResult<String> {
    let key = job.get_item("prompt_id")?.extract::<String>()?;
    if !(1..=100).contains(&key.len())
        || !key
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_'))
    {
        return Err(invalid());
    }
    Ok(key)
}

#[pyfunction]
pub fn face_output(info: &Value<'_>, ident: &str) -> PyResult<String> {
    if let Some(status) = at(info, &["status"]) {
        if !status.is_instance_of::<PyDict>() || is(&status, &["status_str"], "error") {
            return Err(invalid());
        }
    }
    let images = at(info, &["outputs", "4", "images"]).ok_or_else(invalid)?;
    if images.len()? != 1 {
        return Err(invalid());
    }
    let output = images.get_item(0)?;
    if !is(&output, &["type"], "output")
        || output.call_method1("get", ("subfolder",))?.is_truthy()?
    {
        return Err(invalid());
    }
    let name = output.get_item("filename")?.extract::<String>()?;
    let suffix = name
        .strip_prefix(ident)
        .and_then(|s| s.strip_prefix('_'))
        .and_then(|s| s.strip_suffix(".png"))
        .ok_or_else(invalid)?;
    let digits = suffix.strip_suffix('_').unwrap_or(suffix);
    if digits.is_empty() || !digits.bytes().all(|c| c.is_ascii_digit()) {
        return Err(invalid());
    }
    Ok(name)
}
