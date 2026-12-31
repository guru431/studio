//! Обработка файлов формы. Один слот на всю цепочку преобразований.
//! Процесс изолированного Python получает только входной пакет и ограниченное окружение.
use super::{Reply, replies};
use crate::agent_json::json_decode;
use crate::async_task::{Io, Task, Value};
use crate::bounded_body::BoundedBody;
use crate::file_conversion_flow::{FileConversion, file_prepare_fb2, file_searchable_output};
use crate::file_outputs::{file_action_valid, file_upload_count, isolated_python_job};
use pyo3::exceptions::{
    PyException, PyIndexError, PyOSError, PyRecursionError, PyTypeError, PyValueError,
};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};

#[pyfunction]
fn file_upload(action: String, request: Value) -> Task {
    Task::new(move |io| async move {
        let data = io
            .wait(|py| {
                py.import("documents")?
                    .call_method1("read_uploads", (request, file_upload_count(&action)))
            })
            .await?;
        Python::attach(|py| {
            let item = data.bind(py).call_method0("pop")?.get_item(1)?;
            let settings = json_decode(&item)?;
            Ok((data, settings).into_pyobject(py)?.into_any().unbind())
        })
    })
}

async fn convert(io: &Io, plan: &Py<FileConversion>, data: &Value, options: &Value) -> Reply {
    let mut previous = Python::attach(|py| py.None());
    loop {
        let step = Python::attach(|py| -> PyResult<_> {
            let mut item = plan.bind(py).try_borrow_mut()?;
            Ok(item
                .step(data.bind(py).cast()?, previous.bind(py))?
                .map(|(raw, source, target)| (raw.unbind(), source, target)))
        })?;
        let Some((raw, source, target)) = step else {
            break;
        };
        previous = io
            .wait(|py| {
                if target == "fb2" {
                    let tools = py.import("file_tools")?;
                    let args = (
                        wrap_pyfunction!(file_prepare_fb2, py)?,
                        source,
                        raw,
                        tools.getattr("document_worker")?,
                        tools.getattr("office")?,
                    );
                    py.import("asyncio")?.call_method1("to_thread", args)
                } else {
                    py.import("office_preview")?
                        .call_method1("convert", (raw, source, target))
                }
            })
            .await?;
    }
    io.wait(|py| {
        let tools = py.import("file_tools")?;
        let args = (
            plan.getattr(py, "process")?,
            data,
            options,
            tools.getattr("document_worker")?,
            tools.getattr("operation")?,
            py.import("office_preview")?.getattr("OCR_LANGS")?,
        );
        py.import("asyncio")?.call_method1("to_thread", args)
    })
    .await
}

async fn conversion(io: &Io, request: &Value, action: &str, data: Value, opts: Value) -> Reply {
    let plan = Python::attach(|py| {
        let preview = py.import("office_preview")?;
        let plan = FileConversion::new(
            action,
            data.bind(py).cast::<PyList>()?,
            opts.bind(py).cast::<PyDict>()?,
            &preview.getattr("PAIRS")?,
            preview.getattr("READ_AS")?.cast()?,
            &py.import("file_tools")?.getattr("PurePosixPath")?,
        )?;
        Py::new(py, plan)
    })?;
    let result = convert(io, &plan, &data, &opts).await?;
    let (action, result, conversion) = Python::attach(|py| -> PyResult<_> {
        let result = result.bind(py);
        Ok((
            plan.bind(py).getattr("action")?.extract::<String>()?,
            result.get_item(0)?.unbind(),
            result.get_item(1)?.unbind(),
        ))
    })?;
    if action == "document" && Python::attach(|py| result.bind(py).is_instance_of::<PyDict>()) {
        let (uid, markdown) = Python::attach(|py| -> PyResult<_> {
            let uid = request
                .bind(py)
                .getattr("state")?
                .getattr("user")?
                .getattr("id")?;
            Ok((uid.unbind(), result.bind(py).get_item("markdown")?.unbind()))
        })?;
        let document = replies::pdf(io, &uid, &markdown, None).await?;
        return Python::attach(|py| {
            py.import("file_tools")?
                .call_method1("download", ("document.pdf", document))
                .map(Bound::unbind)
        });
    }
    if Python::attach(|py| conversion.is_none(py)) {
        return Ok(result);
    }
    let body = io
        .wait(|py| {
            py.import("office_preview")?
                .call_method1("convert", conversion.bind(py).cast::<PyTuple>()?)
        })
        .await?;
    if action == "searchable" {
        return io
            .wait(|py| {
                let args = (
                    wrap_pyfunction!(file_searchable_output, py)?,
                    body,
                    py.import("documents")?,
                    py.import("file_tools")?.getattr("collection")?,
                );
                py.import("asyncio")?.call_method1("to_thread", args)
            })
            .await;
    }
    Python::attach(|py| {
        let target = conversion.bind(py).get_item(2)?;
        py.import("file_tools")?
            .call_method1("download", (format!("document{target}"), body))
            .map(Bound::unbind)
    })
}

#[pyfunction]
fn file_action(_slot: Value, action: String, request: Value, data: Value, opts: Value) -> Task {
    Task::new(move |io| async move {
        let recheck = || {
            Python::attach(|py| {
                py.import("auth")?
                    .call_method1("recheck", (&request,))
                    .map(|_| ())
            })
        };
        recheck()?;
        match action.as_str() {
            "voice-sample" | "face-service" => {
                let out = io
                    .wait(|py| {
                        py.import("sample_tools")?
                            .call_method1("run", (&request, &action, data, opts))
                    })
                    .await?;
                Python::attach(|py| {
                    py.import("file_tools")?
                        .call_method1("download", out.bind(py).cast::<PyTuple>()?)
                        .map(Bound::unbind)
                })
            }
            "python" => {
                let out = io
                    .wait(|py| py.import("python_tool")?.call_method1("run", (data, opts)))
                    .await?;
                recheck()?;
                let (files, text) = Python::attach(|py| out.bind(py).extract::<(Value, Value)>())?;
                if !Python::attach(|py| files.is_truthy(py))? {
                    return Python::attach(|py| Ok(obj!(py,"text"=>text).into_any().unbind()));
                }
                io.wait(|py| {
                    let collection = py.import("file_tools")?.getattr("collection")?;
                    py.import("asyncio")?
                        .call_method1("to_thread", (collection, files, text))
                })
                .await
            }
            _ => {
                let result = conversion(&io, &request, &action, data, opts).await?;
                recheck()?;
                Ok(result)
            }
        }
    })
}

#[pyfunction]
fn file_execute(action: String, request: Value, data: Value, opts: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            if !file_action_valid(&action, data.bind(py), opts.bind(py))? {
                return Err(PyValueError::new_err(()));
            }
            let slot = py.import("file_tools")?.getattr("SLOTS")?;
            py.import("studio_native")?.call_method1(
                "within",
                (
                    slot,
                    wrap_pyfunction!(file_action, py)?,
                    action,
                    request,
                    data,
                    opts,
                ),
            )
        })
        .await
    })
}

async fn read(io: &Io, proc: &Value) -> Reply {
    io.wait(|py| {
        proc.bind(py)
            .getattr("stdout")?
            .call_method1("read", (65536,))
    })
    .await
}

#[pyfunction]
fn python_exchange(_timeout: Value, proc: Value, payload: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let input = proc.bind(py).getattr("stdin")?;
            input.call_method1("write", (payload,))?;
            input.call_method0("drain")
        })
        .await?;
        Python::attach(|py| {
            proc.bind(py)
                .getattr("stdin")?
                .call_method0("close")
                .map(|_| ())
        })?;
        let mut raw = BoundedBody::new(24 << 20);
        loop {
            let block = read(&io, &proc).await?;
            if !Python::attach(|py| block.is_truthy(py))? {
                break;
            }
            if !Python::attach(|py| raw.append(block.bind(py)))? {
                return Err(PyValueError::new_err(()));
            }
        }
        let status = io.wait(|py| proc.bind(py).call_method0("wait")).await?;
        Python::attach(|py| {
            if status.is_truthy(py)? {
                return Err(PyValueError::new_err(()));
            }
            py.import("python_tool")?
                .call_method1("decode", (raw.take(py)?,))
                .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn file_isolated_python(files: Value, opts: Value) -> Task {
    Task::new(move |io| async move {
        let (argv, payload, deadline, env) = Python::attach(|py| -> PyResult<_> {
            let clean = py.import("documents")?.getattr("clean_name")?;
            let environ = py.import("os")?.getattr("environ")?;
            let command = py.import("python_tool")?.getattr("command")?;
            let (argv, payload, deadline, env) = isolated_python_job(
                files.bind(py),
                opts.bind(py).cast()?,
                &clean,
                &environ,
                &command,
            )?;
            Ok((
                argv.unbind(),
                payload.unbind(),
                deadline.unbind(),
                env.unbind(),
            ))
        })?;
        let proc = io.wait(|py| {
            let asyncio = py.import("asyncio")?;
            let process = asyncio.getattr("subprocess")?;
            let pipe = process.getattr("PIPE")?;
            let options = obj!(py, "stdin"=>&pipe,"stdout"=>&pipe,"stderr"=>process.getattr("DEVNULL")?,"env"=>env);
            let args = py.get_type::<PyTuple>().call1((argv,))?.cast_into::<PyTuple>()?;
            asyncio.call_method("create_subprocess_exec",args,Some(&options))
        }).await?;
        let result = io
            .wait(|py| {
                let timeout = py.import("asyncio")?.call_method1("timeout", (deadline,))?;
                py.import("studio_native")?.call_method1(
                    "within",
                    (
                        timeout,
                        wrap_pyfunction!(python_exchange, py)?,
                        &proc,
                        payload,
                    ),
                )
            })
            .await;
        let running = Python::attach(|py| -> PyResult<bool> {
            if !proc.bind(py).getattr("returncode")?.is_none() {
                return Ok(false);
            }
            proc.call_method0(py, "kill")?;
            Ok(true)
        })?;
        if running {
            // После превышения лимита дочитываем канал без накопления данных.
            loop {
                let block = read(&io, &proc).await?;
                if !Python::attach(|py| block.is_truthy(py))? {
                    break;
                }
            }
            io.wait(|py| proc.bind(py).call_method0("wait")).await?;
        }
        result
    })
}

fn reject_file(error: PyErr, upload: bool) -> Reply {
    Python::attach(|py| {
        let http = py.import("file_tools")?.getattr("HTTPException")?;
        if error.matches(py, &http)? {
            return Err(error);
        }
        let (status, code, message) = if !upload
            && error.matches(py, &py.import("office_preview")?.getattr("PreviewError")?)?
        {
            (
                422,
                "convert",
                "конвертер недоступен или файл не удалось обработать".to_string(),
            )
        } else if error.matches(py, &py.import("documents")?.getattr("DocumentError")?)? {
            let detail = error.value(py);
            (
                detail.getattr("status")?.extract::<u16>()?,
                "document",
                detail.str()?.to_str()?.to_owned(),
            )
        } else if error.is_instance_of::<PyValueError>(py)
            || error.is_instance_of::<PyIndexError>(py)
            || error.is_instance_of::<PyRecursionError>(py)
            || (!upload && error.is_instance_of::<PyException>(py))
        {
            (
                422,
                "format",
                "проверьте файлы, лист и параметры обработки".to_string(),
            )
        } else {
            return Err(error);
        };
        let issue = obj!(py, "code"=>code, "message"=>message);
        Err(PyErr::from_value(http.call1((status, issue))?))
    })
}

#[pyfunction]
fn file_tool_request(action: String, request: Value, input: Option<(Value, Value)>) -> Task {
    Task::new(move |io| async move {
        let (data, options) = if let Some(submitted) = input {
            submitted
        } else {
            // Последняя часть формы содержит настройки, имена файлов и текст не идут в URL.
            let upload = io
                .wait(|py| {
                    let operation = file_upload(action.clone(), request.clone_ref(py));
                    py.import("studio_native")?
                        .call_method1("execute", (operation,))
                })
                .await
                .or_else(|e| reject_file(e, true))?;
            Python::attach(|py| upload.extract(py))?
        };
        io.wait(|py| {
            let operation = file_execute(action, request, data, options);
            py.import("studio_native")?
                .call_method1("execute", (operation,))
        })
        .await
        .or_else(|e| reject_file(e, false))
    })
}

#[pyfunction]
fn file_run_python(files: Value, opts: Value) -> Task {
    Task::new(move |io| async move {
        let result = io
            .wait(|py| {
                let operation = file_isolated_python(files, opts);
                py.import("studio_native")?
                    .call_method1("execute", (operation,))
            })
            .await;
        Python::attach(|py| match result {
            Err(e)
                if e.is_instance_of::<PyOSError>(py)
                    || e.is_instance_of::<PyValueError>(py)
                    || e.is_instance_of::<PyTypeError>(py)
                    || e.is_instance_of::<PyRecursionError>(py) =>
            {
                let words = "Проверьте подтверждение, лимиты и настройку изолированного Python";
                Err(PyErr::from_value(
                    py.import("documents")?
                        .call_method1("DocumentError", (words,))?,
                ))
            }
            other => other,
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(file_tool_request, m)?)?;
    m.add_function(wrap_pyfunction!(file_run_python, m)?)?;
    m.add_function(wrap_pyfunction!(file_upload, m)?)?;
    m.add_function(wrap_pyfunction!(file_execute, m)?)?;
    m.add_function(wrap_pyfunction!(file_isolated_python, m)?)?;
    Ok(())
}
