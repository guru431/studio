//! Вызов инструмента с неизменной парой «сессия, описание». Каталог и
//! текущие разрешения проверяются ещё раз непосредственно перед tools/call.
use crate::async_task::{Task, Value};
use crate::mcp_exchange::mcp_call_arguments;
use crate::mcp_session::mcp_contract_decision;
use crate::source_exchange::{mcp_current_headers, mcp_finish_call, mcp_invocation_ready};
use crate::sqlite::Obj;
use pyo3::exceptions::{PyRecursionError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyDict;

type Dict<'py> = Bound<'py, PyDict>;
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
pub(super) fn mcp_request_headers<'py>(
    session: &Obj<'py>,
    rpc: bool,
    forbidden: &Obj<'py>,
    callbacks: Triple<'py>,
    row: &Obj<'py>,
    refused: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let own = obj!(session.py(),"own"=>true);
    let item = row.call(
        (session.getattr("owner_id")?, session.getattr("sid")?),
        Some(&own),
    )?;
    let Some(headers) = mcp_current_headers(session, &item, rpc, forbidden, callbacks)? else {
        return Err(PyErr::from_value(refused.call1((
            "Подключение MCP изменено или выключено — запустите ответ заново",
        ))?));
    };
    Ok(headers)
}

#[pyfunction]
pub(super) fn mcp_require_contract<'py>(
    sid: &Obj<'py>,
    tools: &Obj<'py>,
    name: &Obj<'py>,
    offered: &Obj<'py>,
    confirmed: &Obj<'py>,
    rule: &Obj<'py>,
    refused: &Obj<'py>,
) -> PyResult<()> {
    let (mode, approved, _): Triple<'py> = rule.call1((sid,))?.extract()?;
    let decision = mcp_contract_decision(
        tools,
        name,
        offered,
        confirmed,
        mode.extract()?,
        approved.cast()?,
    )?;
    let message = match decision {
        "allow" => return Ok(()),
        "changed" => "Контракт инструмента MCP изменился — повторите вызов",
        _ => "Контракт инструмента MCP требует проверки администратора",
    };
    Err(PyErr::from_value(
        refused.call1((message, "catalog_changed"))?,
    ))
}

#[pyclass(module = "studio_native._core")]
struct McpInvocation {
    #[pyo3(get)]
    session: Py<PyAny>,
    #[pyo3(get)]
    spec: Py<PyAny>,
    tool: Py<PyAny>,
    args: Py<PyDict>,
    tools: Py<PyAny>,
    step: Py<PyDict>,
    unified: bool,
}

#[pyfunction]
fn mcp_invocation<'py>(
    tools: &Obj<'py>,
    name: &Obj<'py>,
    arguments: &Obj<'py>,
    unified: bool,
    step: &Dict<'py>,
) -> PyResult<Option<McpInvocation>> {
    let py = tools.py();
    let calls = tools.getattr("calls")?;
    step.set_item("kind", "mcp")?;
    if !calls.contains(name)? {
        step.set_item("tool", name)?;
        step.set_item("error", "Инструмент MCP недоступен")?;
        return Ok(None);
    }
    let (session, tool, server, spec): Four<'py> = calls.get_item(name)?.extract()?;
    step.set_item("server", server)?;
    step.set_item("tool", &tool)?;
    tools.call_method1("_check_call", (&session, &tool, &spec, unified))?;
    let Some(args) = mcp_call_arguments(arguments)? else {
        return Err(PyErr::from_value(py.import("mcp_client")?.call_method1(
            "refused",
            ("Неверные аргументы инструмента MCP",),
        )?));
    };
    Ok(Some(McpInvocation {
        session: session.unbind(),
        spec: spec.unbind(),
        tool: tool.unbind(),
        args: args.unbind(),
        tools: tools.clone().unbind(),
        step: step.clone().unbind(),
        unified,
    }))
}

impl McpInvocation {
    fn check(&self, py: Python<'_>, sending: bool) -> PyResult<()> {
        let client = py.import("mcp_client")?;
        let request = (
            self.session.bind(py).clone(),
            self.tool.bind(py).clone(),
            self.spec.bind(py).clone(),
            self.unified.into_pyobject(py)?.to_owned().into_any(),
        );
        let reached = if sending {
            self.step.bind(py).clone().into_any()
        } else {
            py.None().into_bound(py)
        };
        if !mcp_invocation_ready(
            self.tools.bind(py),
            request,
            self.args.bind(py),
            &client.getattr("has_url")?,
            &reached,
        )? {
            return Err(PyErr::from_value(client.call_method1(
                "refused",
                (client.getattr("URL_REFUSED")?, "protected"),
            )?));
        }
        Ok(())
    }
}

#[pymethods]
impl McpInvocation {
    fn payload<'py>(&self, py: Python<'py>) -> PyResult<Dict<'py>> {
        self.check(py, false)?;
        Ok(obj!(py,"name"=>self.tool.bind(py),"arguments"=>self.args.bind(py)))
    }

    fn reached(&self, py: Python<'_>) -> PyResult<()> {
        self.check(py, true)
    }

    fn failed(&self, unknown: &Obj<'_>, forget: &Obj<'_>) -> PyResult<()> {
        let session = self.session.bind(unknown.py());
        if unknown.call1((session.getattr("error")?,))?.is_truthy()? {
            forget.call1((session.getattr("sid")?,))?;
        }
        Ok(())
    }

    fn complete<'py>(&self, result: &Dict<'py>) -> PyResult<()> {
        let py = result.py();
        let step = self.step.bind(py);
        if self.unified && !result.call_method1("get", ("isError",))?.is_truthy()? {
            step.set_item(
                "structured",
                result.call_method1("get", ("structuredContent",))?,
            )?;
            return Ok(());
        }
        let client = py.import("mcp_client")?;
        let limits = (
            client.getattr("RESULT_TEXT_MAX")?.extract()?,
            client.getattr("RESULT_IMAGE_CHARS")?.extract()?,
            client.getattr("RESULT_IMAGES")?.extract()?,
        );
        let source = (
            self.session.bind(py).clone(),
            self.tools.bind(py).getattr("found")?,
        );
        let only = client.getattr("ONLY_IMAGES")?;
        let words = (
            only.extract()?,
            "Инструмент MCP вернул результат без текста",
        );
        let handlers = (
            client.getattr("_json_head")?,
            client.getattr("mcp_sources")?,
            py.import("mcp_files")?.into_any(),
            py.import("mcp_contracts")?.getattr("features")?,
        );
        mcp_finish_call(
            result,
            step,
            source,
            &client.getattr("RESULT_IMAGE_TYPES")?,
            limits,
            words,
            handlers,
        )
    }
}

#[pyfunction]
fn mcp_invoke(
    tools: Value,
    name: Value,
    arguments: Value,
    unified: bool,
    confirmed: Value,
) -> Task {
    Task::new(move |io| async move {
        let step = Python::attach(|py| PyDict::new(py).unbind());
        let result: PyResult<()> = async {
            let command = Python::attach(|py| {
                mcp_invocation(
                    tools.bind(py),
                    name.bind(py),
                    arguments.bind(py),
                    unified,
                    step.bind(py),
                )?
                .map(|command| Py::new(py, command))
                .transpose()
            })?;
            let Some(command) = command else {
                return Ok(());
            };
            io.wait(|py| command.borrow(py).session.bind(py).call_method0("ensure"))
                .await?;
            let params = Python::attach(|py| command.borrow(py).payload(py).map(Bound::unbind))?;
            let reply = io
                .wait(|py| {
                    let client = py.import("mcp_client")?;
                    let action = command.borrow(py);
                    let options = obj!(py, "max_bytes" => client.getattr("CALL_MAX_BYTES")?,
                    "offered_tool" => &action.spec, "confirmed_contract" => confirmed,
                    "on_call" => command.getattr(py, "reached")?);
                    action.session.bind(py).call_method(
                        "rpc",
                        ("tools/call", params),
                        Some(&options),
                    )
                })
                .await;
            Python::attach(|py| {
                let client = py.import("mcp_client")?;
                match reply {
                    Ok(value) => command.borrow(py).complete(value.bind(py).cast()?),
                    Err(err) if err.matches(py, &client.getattr("HTTPException")?)? => {
                        command.borrow(py).failed(
                            &client.getattr("_unknown_tool")?,
                            &client.getattr("mcp_sources")?.getattr("forget")?,
                        )?;
                        Err(err)
                    }
                    Err(err) => Err(err),
                }
            })
        }
        .await;
        Python::attach(|py| {
            if let Err(err) = result {
                if err.matches(py, &py.import("mcp_client")?.getattr("HTTPException")?)? {
                    step.bind(py).set_item(
                        "error",
                        err.value(py).getattr("detail")?.get_item("message")?,
                    )?;
                } else if err.is_instance_of::<PyValueError>(py)
                    || err.is_instance_of::<PyTypeError>(py)
                    || err.is_instance_of::<PyRecursionError>(py)
                {
                    step.bind(py)
                        .set_item("error", "Неверные аргументы или результат MCP")?;
                } else {
                    return Err(err);
                }
            }
            Ok(step.into_any())
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mcp_invoke, m)?)?;
    m.add_class::<McpInvocation>()?;
    m.add_function(wrap_pyfunction!(mcp_invocation, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_request_headers, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_require_contract, m)?)?;
    Ok(())
}
