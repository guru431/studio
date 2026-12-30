//! Снимки учёток, авторизация запросов Open WebUI и страницы папки.
use crate::{
    async_task::{Task, Value},
    owui_session::{owui_id_valid, owui_merge_chats},
    sqlite::Obj,
};
use pyo3::exceptions::PyTypeError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Dict<'py> = Bound<'py, PyDict>;

#[derive(Clone, PartialEq, Eq, Hash)]
#[pyclass(module = "studio_native._core", frozen, get_all, eq, hash)]
struct OwuiAccount {
    id: i64,
    user_id: i64,
    label: String,
    base_url: String,
    cert_pem: Option<String>,
    state: String,
    version: Option<String>,
}

#[pymethods]
impl OwuiAccount {
    #[new]
    #[pyo3(signature=(id, user_id, label, base_url, cert_pem, state, version=None))]
    fn new(
        id: i64,
        user_id: i64,
        label: String,
        base_url: String,
        cert_pem: Option<String>,
        state: String,
        version: Option<String>,
    ) -> Self {
        Self {
            id,
            user_id,
            label,
            base_url,
            cert_pem,
            state,
            version,
        }
    }

    #[staticmethod]
    fn from_row(row: &Obj<'_>) -> PyResult<Self> {
        Ok(Self {
            id: row.get_item("id")?.extract()?,
            user_id: row.get_item("user_id")?.extract()?,
            label: row.get_item("label")?.extract()?,
            base_url: row.get_item("base_url")?.extract()?,
            cert_pem: row.get_item("cert_pem")?.extract()?,
            state: row.get_item("state")?.extract()?,
            version: row.get_item("version")?.extract()?,
        })
    }

    #[getter]
    fn name(&self) -> &str {
        &self.label
    }

    fn with_version(&self, version: String) -> Self {
        Self {
            version: Some(version),
            ..self.clone()
        }
    }

    fn with_certificate(&self, pem: String) -> Self {
        Self {
            cert_pem: Some(pem),
            ..self.clone()
        }
    }

    fn refresh<'py>(
        &self,
        payload: &Obj<'py>,
        timeout: &Obj<'py>,
    ) -> PyResult<(String, Dict<'py>)> {
        let url = format!("{}/api/v1/auths/sessions/refresh", self.base_url);
        Ok((
            url,
            obj!(payload.py(), "keyless" => true, "timeout" => timeout, "json" => payload),
        ))
    }

    fn revoke<'py>(
        &self,
        session: &Obj<'py>,
        token: &Obj<'py>,
        timeout: &Obj<'py>,
    ) -> PyResult<Option<(String, Dict<'py>)>> {
        if !owui_id_valid(session, true, false)
            || !token.is_instance_of::<pyo3::types::PyString>()
            || !token.is_truthy()?
        {
            return Ok(None);
        }
        let url = format!("{}/api/v1/auths/sessions/{session}", self.base_url);
        Ok(Some((
            url,
            obj!(token.py(), "auth" => format!("Bearer {token}"), "timeout" => timeout),
        )))
    }
}

#[derive(PartialEq)]
#[pyclass(module = "studio_native._core", get_all, set_all, eq)]
struct OwuiSecret {
    session_id: String,
    refresh_token: String,
    pending_request_id: Option<String>,
}

#[pymethods]
impl OwuiSecret {
    #[new]
    #[pyo3(signature=(session_id, refresh_token, pending_request_id=None))]
    fn new(session_id: String, refresh_token: String, pending_request_id: Option<String>) -> Self {
        Self {
            session_id,
            refresh_token,
            pending_request_id,
        }
    }
}

/// REST and streamed GET share the same retry budget. A resource 401 needs a
/// separate probe of the rejected token. A 401 on that probe is conclusive.
#[pyclass(module = "studio_native._core")]
struct OwuiExchange {
    #[pyo3(get)]
    url: String,
    #[pyo3(get)]
    probe: Option<String>,
    options: Py<PyDict>,
    attempted: bool,
}

#[pymethods]
impl OwuiExchange {
    #[new]
    fn new(
        base: &str,
        path: &str,
        check: &str,
        timeout: &Obj<'_>,
        options: &Dict<'_>,
    ) -> PyResult<Self> {
        if options.contains("auth")? {
            return Err(PyTypeError::new_err(
                "multiple values for keyword argument 'auth'",
            ));
        }
        let fields = options.copy()?;
        fields.set_item("timeout", timeout)?;
        Ok(Self {
            url: format!("{base}{path}"),
            probe: (path != check).then(|| format!("{base}{check}")),
            options: fields.unbind(),
            attempted: false,
        })
    }

    fn authorize<'py>(&self, py: Python<'py>, token: &str) -> PyResult<Dict<'py>> {
        let options = self.options.bind(py).copy()?;
        options.set_item("auth", format!("Bearer {token}"))?;
        Ok(options)
    }

    fn challenge(&mut self, response: &Obj<'_>) -> PyResult<bool> {
        let rejected = response.getattr("status_code")?.eq(401)?;
        let retry = rejected && !self.attempted;
        self.attempted = true;
        Ok(retry)
    }
}

/// Сначала отпускаем поток отвергнутого запроса. Для 401 самого ресурса ключ
/// не меняем, если тот же токен годится для проверки сессии.
#[pyfunction]
fn owui_request(
    account: Value,
    method: String,
    path: &str,
    timeout: &Obj<'_>,
    fields: &Dict<'_>,
    stack: Option<Value>,
) -> PyResult<Task> {
    let py = fields.py();
    let app = py.import("owui")?;
    let tokens = app.getattr("owui_tokens")?.unbind();
    let upstream = app.getattr("upstream")?.unbind();
    let base = account.bind(py).getattr("base_url")?;
    let check = app.getattr("CHECK_PATH")?;
    let mut exchange = OwuiExchange::new(base.extract()?, path, check.extract()?, timeout, fields)?;
    Ok(Task::new(move |io| async move {
        let mut token = io
            .wait(|py| tokens.bind(py).call_method1("access", (&account,)))
            .await?;
        loop {
            let opened = stack
                .as_ref()
                .map(|_| {
                    Python::attach(|py| {
                        py.import("contextlib")?
                            .call_method0("AsyncExitStack")
                            .map(Bound::unbind)
                    })
                })
                .transpose()?;
            let response = io
                .wait(|py| {
                    let options = exchange.authorize(py, token.bind(py).extract()?)?;
                    let args = (&account, &method, &exchange.url);
                    let client = upstream.bind(py);
                    match &opened {
                        Some(guard) => guard.bind(py).call_method1(
                            "enter_async_context",
                            (client.call_method("stream", args, Some(&options))?,),
                        ),
                        None => client.call_method("request", args, Some(&options)),
                    }
                })
                .await?;
            if !Python::attach(|py| exchange.challenge(response.bind(py)))? {
                if let (Some(stack), Some(guard)) = (&stack, opened) {
                    Python::attach(|py| {
                        stack.call_method1(
                            py,
                            "push_async_callback",
                            (guard.getattr(py, "aclose")?,),
                        )
                    })?;
                }
                return Ok(response);
            }
            if let Some(guard) = opened {
                io.wait(|py| guard.bind(py).call_method0("aclose")).await?;
            }
            if let Some(probe) = &exchange.probe {
                let check = io.wait(|py| {
                    let opts = obj!(py, "auth" => format!("Bearer {}", token.bind(py)), "timeout" => py.import("owui")?.getattr("TIMEOUT_SEC")?);
                    upstream.bind(py).call_method("request", (&account, "GET", probe), Some(&opts))
                }).await?;
                if !Python::attach(|py| check.bind(py).getattr("status_code")?.eq(401))? {
                    return Ok(response);
                }
            }
            token = io
                .wait(|py| {
                    tokens.bind(py).call_method(
                        "renew",
                        (&account,),
                        Some(&obj!(py, "force" => true, "stale" => &token)),
                    )
                })
                .await?;
        }
    }))
}

#[pyclass(module = "studio_native._core")]
pub(crate) struct OwuiFolder {
    #[pyo3(get)]
    pub(crate) path: String,
    chats: Py<PyDict>,
    maximum: usize,
    page: usize,
}

#[pymethods]
impl OwuiFolder {
    #[new]
    pub(crate) fn new(py: Python<'_>, folder: &str, maximum: usize) -> Self {
        Self {
            path: format!("/api/v1/chats/folder/{folder}/list"),
            chats: PyDict::new(py).unbind(),
            maximum,
            page: 0,
        }
    }

    pub(crate) fn next_page<'py>(&mut self, py: Python<'py>) -> PyResult<Option<Dict<'py>>> {
        if self.page >= self.maximum {
            return Ok(None);
        }
        self.page += 1;
        Ok(Some(obj!(py, "page" => self.page)))
    }

    pub(crate) fn merge(&mut self, items: &Bound<'_, PyList>) -> PyResult<()> {
        if !owui_merge_chats(self.chats.bind(items.py()), items)? {
            self.maximum = self.page;
        }
        Ok(())
    }

    pub(crate) fn result<'py>(&self, py: Python<'py>) -> PyResult<Dict<'py>> {
        Ok(obj!(py, "chats" => self.chats.bind(py).values()))
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<OwuiAccount>()?;
    m.add_class::<OwuiSecret>()?;
    m.add_class::<OwuiExchange>()?;
    m.add_function(wrap_pyfunction!(owui_request, m)?)?;
    m.add_class::<OwuiFolder>()
}
