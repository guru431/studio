//! Запросы к сервисам образцов, согласование озвучки и публикация результатов медиатеки.
use crate::{
    agent_json::json_decode,
    async_task::{Task, Value},
    audio_wire::sample_target,
    bounded_body::collect_body,
    media_requests::workbench_broker_socket,
    narration::speech_capacity,
    processing_flows::media_delivery::send_result,
    speech_sources::SpeechSubmission,
};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{
    PyAttributeError, PyEOFError, PyFileNotFoundError, PyKeyError, PyOSError, PyTypeError,
    PyValueError,
};
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[pyfunction]
fn sample_read_response(response: Value, limit: usize) -> Task {
    Task::new(move |io| async move {
        let chunks = Python::attach(|py| {
            let response = response.bind(py);
            response.call_method0("raise_for_status")?;
            let source = response.call_method0("aiter_bytes")?;
            py.import("builtins")?
                .call_method1("aiter", (source,))
                .map(Bound::unbind)
        })?;
        let data = collect_body(io, chunks, limit).await?;
        if Python::attach(|py| data.is_none(py)) {
            return Err(PyValueError::new_err(()));
        }
        Ok(data)
    })
}

#[pyfunction]
fn sample_send_request(
    request: Value,
    service: (Value, Py<PyDict>),
    route: Value,
    method: Value,
    limit: usize,
    raw: bool,
    kwargs: Py<PyDict>,
) -> Task {
    Task::new(move |io| async move {
        let (base, options) = service;
        let result = io.wait(|py| {
            let app = py.import("sample_tools")?;
            app.getattr("auth")?.call_method1("recheck", (&request,))?;
            if app.getattr("cleaner_route")?.call_method1("is_external_url", (&base,))?.is_truthy()? {
                let detail = obj!(py, "code"=>"internal", "message"=>"Нужен разрешённый внутренний адрес HTTPS");
                return Err(PyErr::from_value(app.call_method1("HTTPException", (403, detail))?));
            }
            // Параметры запроса не могут затереть заголовки подключения.
            let args = options.bind(py).copy()?;
            for (key, value) in kwargs.bind(py) {
                if args.contains(&key)? {
                    return Err(PyTypeError::new_err("duplicate service option"));
                }
                args.set_item(key, value)?;
            }
            let identity = app.call_method("SimpleNamespace", (), Some(&obj!(py, "id"=>"sample")))?;
            let stream = app.getattr("upstream")?.call_method("stream", (identity, method, base.bind(py).add(route)?), Some(&args))?;
            let read = app.getattr("core")?.getattr("sample_read_response")?;
            py.import("studio_native")?.call_method1("within", (stream, read, limit))
        }).await?;
        Python::attach(|py| {
            py.import("sample_tools")?
                .getattr("auth")?
                .call_method1("recheck", (request,))?;
            if raw {
                Ok(result)
            } else {
                json_decode(result.bind(py)).map(Bound::unbind)
            }
        })
    })
}

#[pyfunction]
fn sample_run_service(request: Value, action: String, files: Value, options: Py<PyDict>) -> Task {
    Task::new(move |io| async move {
        let kind = Python::attach(|py| match sample_target(&action, options.bind(py))? {
            Some(kind) => Ok(kind),
            None => Err(PyErr::from_value(py.import("documents")?.call_method1(
                "DocumentError",
                ("Подтвердите передачу файлов внутреннему сервису",),
            )?)),
        })?;
        let result = io
            .wait(|py| {
                let app = py.import("sample_tools")?;
                let send = app.call_method1("service", (kind, request))?;
                let timer = app.getattr("asyncio")?.call_method1("timeout", (150,))?;
                let call = app.getattr(if kind == "speech" { "voice" } else { "face" })?;
                py.import("studio_native")?
                    .call_method1("scoped", (timer, call, send, files, options))
            })
            .await;
        let Err(error) = result else {
            return result;
        };
        Python::attach(|py| {
            let app = py.import("sample_tools")?;
            let document = app.getattr("documents")?.getattr("DocumentError")?;
            if error.is_instance(py, &document)
                || error.is_instance(py, &app.getattr("HTTPException")?)
            {
                return Err(error);
            }
            if error.is_instance_of::<PyKeyError>(py)
                || error.is_instance_of::<PyValueError>(py)
                || error.is_instance_of::<PyTypeError>(py)
                || error.is_instance_of::<PyAttributeError>(py)
                || error.is_instance_of::<PyOSError>(py)
                || error.is_instance_of::<PyEOFError>(py)
                || error.is_instance(py, &app.getattr("httpx")?.getattr("HTTPError")?)
                || error.is_instance(py, &app.getattr("upstream")?.getattr("UpstreamRefused")?)
                || error.is_instance(py, &app.getattr("wave")?.getattr("Error")?)
            {
                return Err(PyErr::from_value(
                    document.call1(("Проверьте образец и подключение внутреннего сервиса",))?,
                ));
            }
            Err(error)
        })
    })
}

#[pyfunction]
fn speech_tool_capacity(session: Value) -> Task {
    Task::new(move |_| async move {
        Python::attach(|py| {
            let (_, tool, _): (Value, Value, Value) = session.extract(py)?;
            let maximum = py.import("speeches")?.getattr("TEXT_MAX")?.extract()?;
            speech_capacity(tool.bind(py), maximum).into_py_any(py)
        })
    })
}

#[pyfunction]
fn speech_submit_request(uid: i64, body: Value, request: Value, edit: Option<String>) -> Task {
    Task::new(move |io| async move {
        let plan =
            Python::attach(|py| SpeechSubmission::new(uid, body.bind(py), request.bind(py), edit))?;
        let limit = if Python::attach(|py| plan.source.is_none(py)) {
            Python::attach(|py| py.None())
        } else {
            io.wait(|py| {
                let tool = py
                    .import("mcp_sections")?
                    .call_method1("media_tool", (uid, "speech", &plan.source))?;
                let read = py
                    .import("speeches")?
                    .getattr("core")?
                    .getattr("speech_tool_capacity")?;
                py.import("studio_native")?
                    .call_method1("within", (tool, read))
            })
            .await?
        };
        // Отзываемые права повторно проверяются после выхода из контекста MCP.
        Python::attach(|py| {
            plan.submit(&py.import("state")?.getattr("DB")?, limit.bind(py))
                .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn workbench_start_broker() -> Task {
    Task::new(move |io| async move {
        let broker = Python::attach(|py| -> PyResult<_> {
            let app = py.import("media_workbench")?;
            let root = app.getattr("spool")?.call_method0("root")?;
            let Some(socket) =
                workbench_broker_socket(&root, &app.getattr("stat")?.getattr("S_ISSOCK")?)?
            else {
                return Ok(None);
            };
            let options = obj!(py, "job_allowed"=>app.getattr("_job_allowed")?);
            let broker = app.getattr("media_broker")?.call_method(
                "Broker",
                (socket, app.getattr("_policy")?),
                Some(&options),
            )?;
            Ok(Some(broker.unbind()))
        })?;
        let Some(broker) = broker else {
            return Ok(Python::attach(|py| py.None()));
        };
        io.wait(|py| broker.bind(py).call_method0("start")).await?;
        Python::attach(|py| py.import("media_workbench")?.setattr("BROKER", &broker))?;
        Ok(broker)
    })
}

#[pyfunction]
fn workbench_publish_result(request: Value, id: Value, file: Value, body: Value) -> Task {
    Task::new(move |io| async move {
        let (uid, target, name) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("media_workbench")?;
            let (target, name): (Value, Value) = app
                .call_method1("finished_file", (&request, id, file))?
                .extract()?;
            let uid = request
                .bind(py)
                .getattr("state")?
                .getattr("user")?
                .getattr("id")?
                .extract::<i64>()?;
            Ok((uid, target, name))
        })?;
        let result = send_result(io, uid, request, body, target, name).await;
        let Err(error) = result else {
            return result;
        };
        Python::attach(|py| {
            let app = py.import("media_workbench")?;
            let media = app.getattr("media")?;
            if error.is_instance_of::<PyFileNotFoundError>(py) {
                app.call_method1("fail", (404, "not_found", "Файл не найден"))?;
            } else if error.is_instance(py, &media.getattr("TooBig")?) {
                app.call_method1("fail", (413, "too_large", "файл больше 1 ГиБ"))?;
            } else if error.is_instance(py, &media.getattr("StorageError")?) {
                let storage = app.getattr("forms")?.getattr("STORAGE")?;
                return Err(PyErr::from_value(
                    app.call_method1("HTTPException", (503, storage))?,
                ));
            }
            Err(error)
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(sample_read_response, m)?)?;
    m.add_function(wrap_pyfunction!(sample_send_request, m)?)?;
    m.add_function(wrap_pyfunction!(sample_run_service, m)?)?;
    m.add_function(wrap_pyfunction!(speech_tool_capacity, m)?)?;
    m.add_function(wrap_pyfunction!(speech_submit_request, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_start_broker, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_publish_result, m)?)
}
