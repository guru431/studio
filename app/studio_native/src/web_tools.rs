//! Выбор поиска, чтение результатов и выдача ранее проверенной страницы.
use super::{Dict, Obj, web_search_fallback};
use crate::{
    async_task::{Task, Value},
    directory_search::{check_web, web_search_choice},
    reader::research_text,
    search_results::ddgs_step,
    web_responses::{web_failure, web_limits},
};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyException, PyTimeoutError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PySlice, PyString, PyTuple};

type Request<'py> = (String, String, Dict<'py>, Obj<'py>);
type Providers<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Step<'py> = (Option<&'static str>, Obj<'py>);

enum Stage {
    Start,
    Local,
    Primary,
    Exa(usize),
    Read(usize),
    Research(Py<PyDict>, usize),
    Finish,
}

/// One tool invocation. The host awaits requests, the state machine decides which
/// provider, if any, can receive the query. A key is read only after local misses.
#[pyclass(module = "studio_native._core")]
struct WebTool {
    kind: String,
    param: String,
    args: Py<PyDict>,
    value: Py<PyAny>,
    kinds: Py<PyAny>,
    results: usize,
    url_max: usize,
    page_max: usize,
    stage: Stage,
}

impl WebTool {
    fn search_result<'py>(&mut self, data: Dict<'py>, count: usize) -> PyResult<Step<'py>> {
        if count == 0 {
            return Ok((None, data.into_any()));
        }
        let rows = data.as_any().get_item("results")?.get_item(PySlice::new(
            data.py(),
            0,
            count as isize,
            1,
        ))?;
        self.stage = Stage::Research(data.unbind(), count);
        Ok((Some("research"), rows))
    }
}

#[pymethods]
impl WebTool {
    #[new]
    fn new(plan: Request<'_>, kinds: Py<PyAny>, limits: (usize, usize, usize)) -> Self {
        let (kind, param, args, value) = plan;
        let (results, url_max, page_max) = limits;
        Self {
            kind,
            param,
            args: args.unbind(),
            value: value.unbind(),
            kinds,
            results,
            url_max,
            page_max,
            stage: Stage::Start,
        }
    }

    fn step<'py>(&mut self, data: &Obj<'py>, providers: Providers<'py>) -> PyResult<Step<'py>> {
        let py = data.py();
        let (key, primary, active, error) = providers;
        let value = self.value.bind(py);
        let args = self.args.bind(py);
        let kinds = self.kinds.bind(py);
        let preferred = match std::mem::replace(&mut self.stage, Stage::Finish) {
            Stage::Start => {
                check_web(&active, &error)?;
                let action = match self.kind.as_str() {
                    "youtube" => "youtube",
                    "search" => {
                        self.stage = Stage::Local;
                        "ddgs"
                    }
                    _ => {
                        self.stage =
                            Stage::Read(web_limits(args, false, kinds, self.page_max, &error)?);
                        "page"
                    }
                };
                return Ok((Some(action), value.clone()));
            }
            Stage::Local => {
                let (found, retry) = web_search_fallback(
                    value.extract()?,
                    data,
                    self.results,
                    self.url_max,
                    &primary,
                    &active,
                )?;
                if retry {
                    self.stage = Stage::Primary;
                    return Ok((Some("primary"), value.clone()));
                }
                found
            }
            Stage::Primary => ddgs_step(value.extract()?, data, self.results, self.url_max)?,
            Stage::Exa(count) => return self.search_result(data.cast::<PyDict>()?.clone(), count),
            Stage::Research(result, count) => {
                let result = result.into_bound(py);
                let text = result.as_any().get_item("text")?;
                result.set_item(
                    "text",
                    research_text(text.extract()?, data.extract()?, self.page_max / count),
                )?;
                return Ok((None, result.into_any()));
            }
            Stage::Read(size) => {
                if args.contains("max_chars")? {
                    let head = PySlice::new(py, 0, size as isize, 1);
                    data.set_item("text", data.get_item("text")?.get_item(head)?)?;
                }
                return Ok((None, data.clone()));
            }
            Stage::Finish => return Ok((None, data.clone())),
        };
        let none = py.None().into_bound(py);
        let (count, fallback) = web_search_choice(
            args,
            kinds,
            self.page_max,
            preferred.as_ref().map(|d| d.as_any()).unwrap_or(&none),
            &key,
            &active,
            &error,
        )?;
        if let Some(result) = preferred {
            return self.search_result(result, count);
        }
        if let Some(token) = fallback.filter(|t| !t.is_none()) {
            self.stage = Stage::Exa(count);
            return Ok((Some("exa"), (token, value).into_bound_py_any(py)?));
        }
        Ok((
            None,
            web_failure(&self.kind, &self.param, value, &none)?.into_any(),
        ))
    }

    fn failure<'py>(&self, exc: &Obj<'py>, tool_error: &Obj<'py>) -> PyResult<Dict<'py>> {
        let py = exc.py();
        let reason = if exc.is_instance(tool_error)? {
            exc.getattr("args")?.get_item(0)?
        } else {
            let message = format!("сбой инструмента: {}", exc.get_type().name()?);
            PyString::new(py, &message).into_any()
        };
        web_failure(&self.kind, &self.param, self.value.bind(py), &reason)
    }
}

#[pyfunction]
pub(crate) fn web_run(
    plan: Request<'_>,
    kinds: Value,
    limits: (usize, usize, usize),
    providers: (Value, Value, Value, Value),
    cache: Value,
) -> Task {
    let mut tool = WebTool::new(plan, kinds, limits);
    let (key, primary, active, error) = providers;
    Task::new(move |io| async move {
        let run: PyResult<Value> = async {
            let mut data = Python::attach(|py| py.None());
            loop {
                let (action, value) = Python::attach(|py| {
                    let providers = (
                        key.bind(py).clone(),
                        primary.bind(py).clone(),
                        active.bind(py).clone(),
                        error.bind(py).clone(),
                    );
                    tool.step(data.bind(py), providers)
                        .map(|(action, value)| (action, value.unbind()))
                })?;
                let Some(action) = action else {
                    return Ok(value);
                };
                let response = io
                    .wait(|py| {
                        let web = py.import("web")?;
                        match action {
                            "youtube" => web.call_method1("youtube", (value,)),
                            "ddgs" => web
                                .getattr("asyncio")?
                                .call_method1("to_thread", (web.getattr("ddgs_search")?, value)),
                            "primary" => primary.bind(py).call1((value,)),
                            "exa" => web.call_method1("search", value.bind(py).cast::<PyTuple>()?),
                            "research" => web.call_method1("_research", (value, &cache, &active)),
                            "page" => web.call_method1("_cached", (value, &key, &cache)),
                            _ => unreachable!(),
                        }
                    })
                    .await;
                // Только у поиска через MCP таймаут разрешает переход к следующему провайдеру.
                data = match response {
                    Err(e)
                        if action == "primary"
                            && Python::attach(|py| e.is_instance_of::<PyTimeoutError>(py)) =>
                    {
                        Python::attach(|py| py.None())
                    }
                    other => other?,
                };
            }
        }
        .await;
        Python::attach(|py| match run {
            Err(e) if e.is_instance_of::<PyException>(py) => tool
                .failure(e.value(py), error.bind(py))
                .map(|d| d.into_any().unbind()),
            other => other,
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(web_run, m)?)?;
    m.add_class::<WebTool>()
}
