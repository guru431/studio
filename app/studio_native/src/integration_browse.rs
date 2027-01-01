//! Папки и выбор модели Open WebUI. Дополнительные запросы подсказок и последнего чата независимы.
use crate::async_task::{Io, Task, Value, gather};
use crate::owui_exchange::OwuiFolder;
use crate::owui_responses::OwuiResponses;
use crate::owui_session::owui_model_list;
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

#[pyfunction]
fn owui_folder_chats(account: Value, id: String, max: usize) -> Task {
    Task::new(move |io| async move {
        let mut folder = Python::attach(|py| OwuiFolder::new(py, &id, max));
        while let Some(params) =
            Python::attach(|py| folder.next_page(py).map(|p| p.map(Bound::unbind)))?
        {
            let response = io
                .wait(|py| {
                    let options = obj!(py, "params"=>params);
                    py.import("owui")?.call_method(
                        "call",
                        (&account, "GET", &folder.path),
                        Some(&options),
                    )
                })
                .await?;
            Python::attach(|py| {
                let items = py
                    .import("owui")?
                    .call_method1("_chats", (&account, response))?;
                folder.merge(items.cast()?)
            })?;
        }
        Python::attach(|py| Ok(folder.result(py)?.into_any().unbind()))
    })
}

struct Catalog {
    account: Value,
    replies: Py<OwuiResponses>,
}

impl Catalog {
    async fn get(&self, io: &Io, path: &str) -> PyResult<Value> {
        io.wait(|py| {
            py.import("owui")?
                .call_method1("call", (&self.account, "GET", path))
        })
        .await
    }

    async fn latest(&self, io: &Io, known: Value) -> PyResult<Value> {
        let result = async {
            let page = io
                .wait(|py| {
                    let options = obj!(py,"params"=>obj!(py,"page"=>1));
                    py.import("owui")?.call_method(
                        "call",
                        (&self.account, "GET", "/api/v1/chats/"),
                        Some(&options),
                    )
                })
                .await?;
            let path = Python::attach(|py| {
                self.replies
                    .get()
                    .latest_path(self.account.bind(py), page.bind(py))
            })?;
            let Some(path) = path else {
                return Ok(Python::attach(|py| py.None()));
            };
            let chat = self.get(io, &path).await?;
            Python::attach(|py| {
                self.replies
                    .get()
                    .latest_model(self.account.bind(py), chat.bind(py), known.bind(py))?
                    .into_py_any(py)
            })
        }
        .await;
        Self::optional(result, false)
    }

    async fn suggestions(&self, io: &Io, language: Value) -> PyResult<Value> {
        let result = async {
            let config = self.get(io, "/api/config").await?;
            Python::attach(|py| {
                let language = language.bind(py).extract()?;
                self.replies
                    .get()
                    .suggestions(self.account.bind(py), config.bind(py), language)?
                    .into_py_any(py)
            })
        }
        .await;
        Self::optional(result, true)
    }

    fn optional(result: PyResult<Value>, list: bool) -> PyResult<Value> {
        Python::attach(|py| match result {
            Err(e) if e.matches(py, &py.import("owui")?.getattr("HTTPException")?)? => {
                Ok(if list {
                    PyList::empty(py).into_any().unbind()
                } else {
                    py.None()
                })
            }
            other => other,
        })
    }

    fn copy(&self, py: Python<'_>) -> Self {
        Self {
            account: self.account.clone_ref(py),
            replies: self.replies.clone_ref(py),
        }
    }
}

#[pyfunction]
fn owui_catalog_models(account: Value, language: Value, replies: Py<OwuiResponses>) -> Task {
    Task::new(move |io| async move {
        let catalog = Catalog { account, replies };
        let response = catalog.get(&io, "/api/models").await?;
        let (found, known, global) = Python::attach(|py| {
            let account = catalog.account.bind(py);
            let language = language.bind(py).extract()?;
            let (found, known, global) =
                catalog
                    .replies
                    .get()
                    .models(account, response.bind(py), language)?;
            Ok::<_, PyErr>((found.unbind(), known.into_py_any(py)?, global))
        })?;
        let (default, suggestions) = if global {
            let extra = io
                .wait(|py| {
                    let first = catalog.copy(py);
                    let second = catalog.copy(py);
                    let lang = language.clone_ref(py);
                    let tasks = vec![
                        Task::new(move |io| async move { first.latest(&io, known).await }),
                        Task::new(move |io| async move { second.suggestions(&io, lang).await }),
                    ];
                    gather(py, tasks)
                })
                .await?;
            Python::attach(|py| {
                let values = extra.bind(py);
                Ok::<_, PyErr>((values.get_item(0)?.unbind(), values.get_item(1)?.unbind()))
            })?
        } else {
            let default = if Python::attach(|py| found.bind(py).is_empty()) {
                Python::attach(|py| py.None())
            } else {
                catalog.latest(&io, known).await?
            };
            (
                default,
                Python::attach(|py| PyList::empty(py).into_any().unbind()),
            )
        };
        Python::attach(|py| {
            Ok(owui_model_list(
                found.bind(py),
                default.bind(py),
                language.bind(py),
                suggestions.bind(py),
            )?
            .into_any()
            .unbind())
        })
    })
}

#[pyfunction]
pub(crate) fn owui_set_pin(
    account: Value,
    chat: String,
    desired: bool,
    request: Value,
    replies: Py<OwuiResponses>,
) -> Task {
    Task::new(move |io| async move {
        // Удалённый метод меняет состояние на противоположное. Вызов выполняется под chat_lock.
        let path = format!("/api/v1/chats/{chat}");
        let mut update = false;
        loop {
            let response = io
                .wait(|py| {
                    let app = py.import("owui")?;
                    app.getattr("auth")?.call_method1("recheck", (&request,))?;
                    let (method, action) = if update {
                        ("POST", "pin")
                    } else {
                        ("GET", "pinned")
                    };
                    app.call_method1("call", (&account, method, format!("{path}/{action}")))
                })
                .await?;
            let value = Python::attach(|py| {
                let target = (!update).then_some(desired);
                let item = replies
                    .get()
                    .pinned(account.bind(py), response.bind(py), target)?;
                Ok::<_, PyErr>(item.map(|d| d.into_any().unbind()))
            })?;
            if let Some(value) = value {
                return Ok(value);
            }
            if update {
                return Ok(Python::attach(|py| py.None()));
            }
            update = true;
        }
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(owui_folder_chats, m)?)?;
    m.add_function(wrap_pyfunction!(owui_catalog_models, m)?)?;
    m.add_function(wrap_pyfunction!(owui_set_pin, m)?)?;
    Ok(())
}
