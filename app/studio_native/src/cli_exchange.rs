//! Профиль Studio CLI, серверная проба и повторная авторизация собранного запроса.
use crate::{
    agent_exchange::cli_response,
    async_task::{Task, Value},
    bridge_connections::cli_prepare_turn,
    bridge_tasks::cli_prepare_request,
    cli::cli_payload,
    cli_controls::cli_check_probe,
    cli_controls::cli_probe_target,
    cli_session::cli_valid_endpoint,
    cli_session::{CliChunks, cli_response_status},
    file_intake::cli_probe_body,
    relay::cli_route,
    sqlite::Obj,
    tool_models::cli_config_error,
};
use pyo3::exceptions::{PyRecursionError, PyTimeoutError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyTuple};

type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Request<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Dict<'py> = Bound<'py, PyDict>;
type Tuple<'py> = Bound<'py, PyTuple>;

fn invalid<T>(error: &Obj<'_>, message: &str) -> PyResult<T> {
    let detail = obj!(error.py(),"code"=>"studio_cli","message"=>message);
    Err(PyErr::from_value(error.call1((422, detail))?))
}

#[pyfunction]
pub(super) fn cli_profile_input<'py>(
    raw: &Obj<'py>,
    model: &Obj<'py>,
    httpx: &Obj<'py>,
    gateway: &Obj<'py>,
    catalog: (Dict<'py>, Tuple<'py>),
    encrypt: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<Pair<'py>> {
    let py = raw.py();
    let parse = || -> PyResult<Triple<'py>> {
        let config = model.call_method1("model_validate_json", (raw,))?;
        let url = config.getattr("api_url")?.call_method1("rstrip", ("/",))?;
        config.setattr("api_url", &url)?;
        let target = httpx.call_method1("URL", (&url,))?;
        Ok((config, url, target))
    };
    let (config, url, target) = match parse() {
        Err(e)
            if e.is_instance_of::<PyValueError>(py)
                || e.is_instance(py, &httpx.getattr("InvalidURL")?) =>
        {
            return invalid(error, "Проверьте параметры Studio CLI");
        }
        result => result?,
    };
    if !cli_valid_endpoint(url.extract()?, &target)? {
        return invalid(error, "Укажите адрес шлюза без пути, логина и параметров");
    }
    if config.getattr("enabled")?.is_truthy()? && !gateway.call1((url,))?.is_truthy()? {
        return invalid(
            error,
            "Проверьте адрес шлюза, список разрешённых адресов и правила Cleaner",
        );
    }
    let args = obj!(py, "exclude"=>PySet::new(py,["api_url"])?);
    let values = config.call_method("model_dump", (), Some(&args))?;
    if let Some(message) = cli_config_error(&values, &catalog.0, &catalog.1)? {
        return invalid(error, message);
    }
    let key = config.getattr("api_key")?;
    let encrypted = if key.is_truthy()? {
        encrypt.call1((key,))?
    } else {
        py.None().into_bound(py)
    };
    Ok((config, encrypted))
}

#[pyfunction]
pub(super) fn cli_configure_request<'py>(
    db: &Obj<'py>,
    scope: (i64, i64, &str, bool),
    args: &Dict<'py>,
    catalog: (Dict<'py>, Tuple<'py>),
    prepare: Request<'py>,
    checks: Triple<'py>,
) -> PyResult<()> {
    let (uid, aid, op, android) = scope;
    let (require, settings, token, clock) = prepare;
    require.call1((uid,))?;
    let creation = (op == "turn").then_some((uid, aid, token, clock));
    let data = settings.call0()?.cast_into::<PyDict>()?;
    let error = checks.2.clone();
    match cli_prepare_turn(db, args, &data, catalog, android, creation, checks) {
        Err(e) if e.is_instance_of::<PyValueError>(db.py()) => {
            invalid(&error, "Модель Studio CLI задаёт администратор")
        }
        result => result,
    }
}

#[pyfunction]
fn cli_probe_request<'py>(
    target: &Tuple<'py>,
    kind: Option<&str>,
    path: &str,
    decrypt: &Obj<'py>,
) -> PyResult<(Obj<'py>, Dict<'py>)> {
    let py = target.py();
    let url = target.get_item(1)?.getattr("api_url")?.add(path)?;
    let token = decrypt.call1((target.get_item(0)?.get_item("token_enc")?,))?;
    let headers = obj!(py, "anthropic-version"=>"2023-06-01");
    let body = cli_probe_body(kind, &target.get_item(3)?)?;
    let fields = obj!(py,"headers"=>headers,"auth"=>format!("Bearer {token}"),"json"=>body,"timeout"=>target.get_item(4)?);
    Ok((url, fields))
}

#[pyfunction]
fn cli_probe_reply<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    response: &Obj<'py>,
    kind: Option<&str>,
    target: &Tuple<'py>,
    cli: &Obj<'py>,
) -> PyResult<Option<Dict<'py>>> {
    if !cli.call_method1("allowed", (uid,))?.is_truthy()? {
        return Ok(None);
    }
    cli_check_probe(db, response, kind, target, &cli.getattr("vision")?).map(Some)
}

// От проверки маршрута до второго чтения прав сохраняется только конфигурация.
// Зашифрованный ключ берётся из второй проверки. Блоки освобождаются сразу после разбора.
#[pyclass]
struct CliExchange {
    route: Py<PyTuple>,
    initial: Py<PyAny>,
    parts: Option<Py<PyList>>,
}

#[pymethods]
impl CliExchange {
    #[new]
    fn new<'py>(
        link: &Obj<'py>,
        first: &Dict<'py>,
        paths: &Tuple<'py>,
        authorize: &Obj<'py>,
    ) -> PyResult<Self> {
        let route = cli_route(first, paths)?;
        let initial = authorize
            .call1((link, route.get_item(1)?, route.get_item(3)?))?
            .get_item(0)?;
        Ok(Self {
            route: route.unbind(),
            initial: initial.unbind(),
            parts: Some(PyList::empty(first.py()).unbind()),
        })
    }

    fn append(&self, chunk: &Obj<'_>, complete: bool) -> PyResult<bool> {
        self.parts
            .as_ref()
            .ok_or_else(|| PyValueError::new_err("closed"))?
            .bind(chunk.py())
            .append(chunk)?;
        Ok(complete)
    }

    fn decode<'py>(
        &mut self,
        py: Python<'py>,
        maximum: usize,
        values: usize,
    ) -> PyResult<Dict<'py>> {
        let chunks = self
            .parts
            .take()
            .ok_or_else(|| PyValueError::new_err("closed"))?;
        let purpose = self.route.bind(py).get_item(3)?;
        cli_payload(chunks.bind(py), purpose.extract()?, maximum, values)
    }

    fn prepare<'py>(
        &self,
        link: &Obj<'py>,
        body: &Dict<'py>,
        authorize: &Obj<'py>,
    ) -> PyResult<Request<'py>> {
        let py = link.py();
        let route = self.route.bind(py);
        let purpose = route.get_item(3)?;
        let current = authorize
            .call1((link, route.get_item(1)?, &purpose))?
            .extract()?;
        cli_prepare_request(
            body,
            route.get_item(0)?.extract()?,
            route.get_item(2)?.extract()?,
            &purpose,
            self.initial.bind(py),
            current,
        )
    }
}

#[pyfunction]
fn cli_run_probe(uid: Value, kind: Value) -> Task {
    Task::new(move |io| async move {
        let target = Python::attach(|py| -> PyResult<_> {
            let cli = py.import("studio_cli")?;
            if !cli.call_method1("allowed", (&uid,))?.is_truthy()? {
                return Ok(None);
            }
            Ok(Some(
                cli_probe_target(
                    &py.import("state")?.getattr("DB")?,
                    kind.bind(py),
                    &cli.getattr("Config")?.getattr("model_validate_json")?,
                    &cli.getattr("vision")?,
                    &cli.getattr("gateway")?,
                )?
                .map(Bound::unbind),
            ))
        })?;
        let target = match target {
            None => return Ok(Python::attach(|py| py.None())),
            Some(None) => {
                return Python::attach(|py| Ok(obj!(py,"warning"=>"policy").into_any().unbind()));
            }
            Some(Some(target)) => target,
        };
        let response = io
            .wait(|py| {
                let api = py.import("studio_cli_api")?;
                let (url, options) = cli_probe_request(
                    target.bind(py),
                    kind.bind(py).extract()?,
                    api.getattr("PATHS")?.get_item(0)?.extract()?,
                    &api.getattr("security")?.getattr("decrypt")?,
                )?;
                let caller =
                    api.call_method("SimpleNamespace", (), Some(&obj!(py,"id"=>"studio_cli")))?;
                api.getattr("upstream")?.call_method(
                    "request",
                    (caller, "POST", url),
                    Some(&options),
                )
            })
            .await;
        Python::attach(|py| {
            let reply = response.and_then(|r| {
                cli_probe_reply(
                    &py.import("state")?.getattr("DB")?,
                    uid.bind(py),
                    r.bind(py),
                    kind.bind(py).extract()?,
                    target.bind(py),
                    py.import("studio_cli")?.as_any(),
                )
            });
            let api = py.import("studio_cli_api")?;
            let warning = match reply {
                Ok(Some(data)) => return Ok(data.into_any().unbind()),
                Ok(None) => return Ok(py.None()),
                Err(e) if e.is_instance(py, &api.getattr("InvalidToken")?) => "auth",
                Err(e)
                    if e.is_instance_of::<PyValueError>(py)
                        || e.is_instance_of::<PyRecursionError>(py)
                        || e.is_instance_of::<PyTimeoutError>(py)
                        || e.is_instance(py, &api.getattr("httpx")?.getattr("HTTPError")?)
                        || e.is_instance(
                            py,
                            &api.getattr("upstream")?.getattr("UpstreamRefused")?,
                        ) =>
                {
                    "network"
                }
                Err(e) => return Err(e),
            };
            Ok(obj!(py,"warning"=>warning).into_any().unbind())
        })
    })
}

#[pyfunction]
fn cli_receive_parts(exchange: Py<CliExchange>, queue: Value) -> Task {
    Task::new(move |io| async move {
        loop {
            let part = io.wait(|py| queue.bind(py).call_method0("get")).await?;
            let complete = Python::attach(|py| {
                let (data, end): (Obj<'_>, bool) = part.bind(py).extract()?;
                exchange.borrow(py).append(&data, end)
            })?;
            if complete {
                return Ok(Python::attach(|py| py.None()));
            }
        }
    })
}

// Ответы с ошибкой могут содержать ключ или служебный адрес. Передаём только статус.
#[pyfunction]
fn cli_forward_response(response: Value, link: Value, rid: Value) -> Task {
    Task::new(move |io| async move {
        let (status, stream) = Python::attach(|py| -> PyResult<_> {
            let r = response.bind(py);
            Ok(cli_response_status(
                r.getattr("status_code")?.extract()?,
                r.getattr("headers")?
                    .call_method1("get", ("content-type", ""))?
                    .extract()?,
            ))
        })?;
        if status == 200 {
            io.wait(|py| {
                link.bind(py).call_method1(
                    "send",
                    (cli_response(
                        rid.bind(py),
                        &obj!(py,"status"=>200,"stream"=>stream),
                    )?,),
                )
            })
            .await?;
            let chunks = Python::attach(|py| {
                response
                    .bind(py)
                    .call_method0("aiter_bytes")?
                    .call_method0("__aiter__")
                    .map(Bound::unbind)
            })?;
            while let Some(block) = io.next(&chunks).await? {
                let mut encoded = Python::attach(|py| -> PyResult<_> {
                    let bytes = block.into_bound(py).cast_into::<pyo3::types::PyBytes>()?;
                    Ok(CliChunks::new(bytes.unbind()))
                })?;
                while let Some(chunk) = Python::attach(|py| encoded.__next__(py)) {
                    io.wait(|py| {
                        link.bind(py).call_method1(
                            "send",
                            (cli_response(rid.bind(py), &obj!(py,"data"=>chunk))?,),
                        )
                    })
                    .await?;
                }
            }
            io.wait(|py| {
                link.bind(py).call_method1(
                    "send",
                    (cli_response(rid.bind(py), &obj!(py,"end"=>true))?,),
                )
            })
            .await?;
        }
        Python::attach(|py| Ok(status.into_pyobject(py)?.into_any().unbind()))
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(cli_run_probe, m)?)?;
    m.add_function(wrap_pyfunction!(cli_receive_parts, m)?)?;
    m.add_function(wrap_pyfunction!(cli_forward_response, m)?)?;
    m.add_class::<CliExchange>()?;
    m.add_function(wrap_pyfunction!(cli_profile_input, m)?)?;
    m.add_function(wrap_pyfunction!(cli_configure_request, m)?)?;
    m.add_function(wrap_pyfunction!(cli_probe_request, m)?)?;
    m.add_function(wrap_pyfunction!(cli_probe_reply, m)?)?;
    Ok(())
}
