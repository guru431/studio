//! Публикация хода и вложений Open WebUI. Блокировки остаются у задач asyncio.
use super::{
    Dict, Obj, OwuiUpload, Pair, owui_message_request, owui_send_input, owui_upload_request,
    owui_upload_too_large,
};
use crate::async_task::{Io, Task};
use crate::bounded_body::BoundedBody;
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};

type Handle = Py<PyAny>;
type Drafts = (Handle, Handle, Handle);
type Multipart<'py> = (usize, Obj<'py>, bool, &'static str, Dict<'py>);

/// Activate the turn before sending. A server event can arrive before the POST
/// returns. A failed or cancelled POST cannot leave a turn holding the socket open.
#[pyclass(module = "studio_native._core")]
struct OwuiPost {
    account: Handle,
    chat: Option<String>,
    message: Handle,
    links: Handle,
    permit: Handle,
    drafts: Option<Drafts>,
}

#[pymethods]
impl OwuiPost {
    #[new]
    #[pyo3(signature=(account, chat, message, links, permit, drafts=None))]
    fn new(
        account: Handle,
        chat: Option<String>,
        message: Handle,
        links: Handle,
        permit: Handle,
        drafts: Option<Drafts>,
    ) -> Self {
        Self {
            account,
            chat,
            message,
            links,
            permit,
            drafts,
        }
    }

    fn __enter__(slf: PyRef<'_, Self>) -> PyResult<PyRef<'_, Self>> {
        slf.start(slf.py())?;
        Ok(slf)
    }

    fn received(&mut self, response: &Obj<'_>) -> PyResult<()> {
        let py = response.py();
        if let Some((state, files, release)) = self.drafts.take() {
            release.bind(py).call1((
                state.bind(py).getattr("DB")?,
                self.account.bind(py).getattr("id")?,
                files.bind(py),
                response,
            ))?;
        }
        Ok(())
    }

    fn __exit__(&mut self, error: &Obj<'_>, _value: &Obj<'_>, _trace: &Obj<'_>) -> PyResult<()> {
        if error.is_none() {
            return Ok(());
        }
        self.abort(error.py())
    }
}

impl OwuiPost {
    fn start(&self, py: Python<'_>) -> PyResult<()> {
        self.permit.bind(py).call0()?;
        self.links.bind(py).call_method1(
            "track",
            (
                self.account.bind(py),
                self.chat.as_deref().unwrap_or_default(),
                self.message.bind(py),
            ),
        )?;
        Ok(())
    }

    fn abort(&mut self, py: Python<'_>) -> PyResult<()> {
        // Even if no reply reached us, the remote server could have taken ownership
        // of a draft. Stop tracking regardless of the database write outcome.
        let cleanup = self.received(py.None().bind(py));
        self.links.bind(py).call_method1(
            "untrack",
            (self.account.bind(py).getattr("id")?, self.message.bind(py)),
        )?;
        cleanup
    }

    async fn submit(
        mut self,
        io: &Io,
        path: &str,
        payload: Py<PyDict>,
        finish: impl for<'py> FnOnce(&Self, &Obj<'py>) -> PyResult<Handle>,
    ) -> PyResult<Handle> {
        Python::attach(|py| self.start(py))?;
        let response = io
            .wait(|py| {
                let options = obj!(py,"json"=>payload);
                py.import("owui")?.call_method(
                    "call",
                    (&self.account, "POST", path),
                    Some(&options),
                )
            })
            .await;
        Python::attach(|py| {
            let result = response.and_then(|reply| {
                self.received(reply.bind(py))?;
                finish(&self, reply.bind(py))
            });
            if result.is_err() {
                self.abort(py)?;
            }
            result
        })
    }

    fn build(
        py: Python<'_>,
        account: Handle,
        chat: &Handle,
        message: Handle,
        items: Option<Py<PyList>>,
    ) -> PyResult<Self> {
        let app = py.import("owui")?;
        let drafts = match items {
            Some(items) => Some((
                app.getattr("state")?.unbind(),
                items.into_any(),
                app.getattr("core")?.getattr("owui_sent_files")?.unbind(),
            )),
            None => None,
        };
        Ok(Self::new(
            account,
            chat.extract(py)?,
            message,
            app.getattr("owui_link")?.unbind(),
            app.getattr("require_delivery")?.unbind(),
            drafts,
        ))
    }
}

#[pyclass(module = "studio_native._core")]
struct OwuiIncoming {
    data: BoundedBody,
    error: Handle,
    large: Handle,
    empty: Handle,
}

#[pymethods]
impl OwuiIncoming {
    #[new]
    fn new(
        headers: &Obj<'_>,
        limit: usize,
        error: Handle,
        large: Handle,
        empty: Handle,
    ) -> PyResult<Self> {
        let py = headers.py();
        if owui_upload_too_large(headers, limit as u64)? {
            return Err(PyErr::from_value(
                error.bind(py).call1((413, large.bind(py)))?,
            ));
        }
        Ok(Self {
            data: BoundedBody::new(limit),
            error,
            large,
            empty,
        })
    }

    fn append(&mut self, piece: &Obj<'_>) -> PyResult<()> {
        if !self.data.append(piece)? {
            let py = piece.py();
            return Err(PyErr::from_value(
                self.error.bind(py).call1((413, self.large.bind(py)))?,
            ));
        }
        Ok(())
    }

    fn finish<'py>(
        &mut self,
        request: &Obj<'py>,
        checks: Pair<'py>,
        names: Pair<'py>,
    ) -> PyResult<Multipart<'py>> {
        let py = request.py();
        let data = self.data.take(py)?;
        let size = data.as_bytes().len();
        if size == 0 {
            return Err(PyErr::from_value(
                self.error.bind(py).call1((422, self.empty.bind(py)))?,
            ));
        }
        checks.0.call1((request,))?;
        checks.1.call0()?;
        let (name, image, path, files) =
            owui_upload_request(&request.getattr("headers")?, &data, &names.0, &names.1)?;
        Ok((size, name, image, path, files))
    }
}

async fn draft(
    io: &Io,
    account: &Handle,
    body: Handle,
    chat: &Handle,
    parent: Handle,
    request: Handle,
) -> PyResult<(Handle, Py<PyDict>, Py<PyList>)> {
    let (model, text) = Python::attach(|py| {
        let app = py.import("owui")?;
        let Some((model, text)) = owui_send_input(body.bind(py))? else {
            return Err(PyErr::from_value(
                app.call_method1("HTTPException", (422, app.getattr("EMPTY")?))?,
            ));
        };
        app.call_method0("require_delivery")?;
        Ok((model.unbind(), text.unbind()))
    })?;
    let sid = io
        .wait(|py| py.import("owui_link")?.call_method1("ensure", (account,)))
        .await?;
    let snapshot = io
        .wait(|py| {
            let app = py.import("owui")?;
            let mut calls = Vec::new();
            for path in ["/api/config", "/api/v1/users/user/settings", "/api/models"] {
                calls.push(app.call_method1("call", (account, "GET", path))?);
            }
            calls.push(app.call_method1("_chat_files", (account, chat, &parent))?);
            for id in body.bind(py).getattr("files")?.try_iter()? {
                calls.push(app.call_method1("_attachment", (account, id?))?);
            }
            app.getattr("asyncio")?
                .call_method1("gather", PyTuple::new(py, calls)?)
        })
        .await?;
    Python::attach(|py| {
        let app = py.import("owui")?;
        let all = snapshot.bind(py).cast::<PyList>()?;
        let responses = (all.get_item(0)?, all.get_item(1)?, all.get_item(2)?);
        let fields = (
            model.extract(py)?,
            text.into_bound(py),
            sid.into_bound(py),
            chat.bind(py).clone(),
            parent.into_bound(py),
        );
        let previous = all.get_item(3)?;
        let items = all.get_slice(4, all.len());
        let readers = (
            app.getattr("_ok")?,
            app.getattr("_refused")?,
            app.getattr("upstream")?.getattr("json_body")?,
        );
        let handlers = (
            app.getattr("uuid")?.getattr("uuid4")?,
            app.getattr("clock")?.getattr("NOW")?,
            app.getattr("APPROVAL_MODES")?,
        );
        let Some((answer, payload)) = owui_message_request(
            account.bind(py),
            responses,
            fields,
            previous.cast()?,
            &items,
            readers,
            handlers,
        )?
        else {
            return Err(PyErr::from_value(
                app.call_method1("HTTPException", (422, app.getattr("NO_MODEL")?))?,
            ));
        };
        app.getattr("auth")?.call_method1("recheck", (request,))?;
        Ok((answer.unbind(), payload.unbind(), items.unbind()))
    })
}

#[pyfunction]
fn owui_draft(
    account: Handle,
    body: Handle,
    chat: Handle,
    parent: Handle,
    request: Handle,
) -> Task {
    Task::new(move |io| async move {
        let prepared = draft(&io, &account, body, &chat, parent, request).await?;
        Python::attach(|py| prepared.into_py_any(py))
    })
}

#[pyfunction]
fn owui_send_turn(
    account: Handle,
    body: Handle,
    chat: Handle,
    parent: Handle,
    request: Handle,
) -> Task {
    Task::new(move |io| async move {
        let (message, payload, items) = draft(&io, &account, body, &chat, parent, request).await?;
        let (post, count) = Python::attach(|py| {
            let count = items.bind(py).len();
            let post = OwuiPost::build(py, account, &chat, message, Some(items))?;
            Ok::<_, PyErr>((post, count))
        })?;
        post.submit(&io, "/api/chat/completions", payload, |post, reply| {
            let app = reply.py().import("owui")?;
            app.getattr("_replies")?
                .call_method1(
                    "sent",
                    (
                        &post.account,
                        reply,
                        chat,
                        &post.message,
                        &post.links,
                        count,
                    ),
                )
                .map(Bound::unbind)
        })
        .await
    })
}

#[pyfunction]
pub(crate) fn owui_resolve_turn(account: Handle, chat: Handle, body: Handle) -> Task {
    Task::new(move |io| async move {
        let (message, path, payload, answers) = Python::attach(|py| {
            let app = py.import("owui")?;
            let args = (&chat, &body, app.getattr("ANSWERS")?);
            let resolution = app.getattr("_replies")?.call_method1("resolution", args)?;
            app.call_method0("require_delivery")?;
            let (message, path, payload) = resolution.extract::<(Handle, String, Py<PyDict>)>()?;
            Ok::<_, PyErr>((message, path, payload, body.getattr(py, "answers")?))
        })?;
        if !Python::attach(|py| answers.is_none(py)) {
            let response = io
                .wait(|py| {
                    let path = format!("/api/v1/chats/{}", chat.bind(py));
                    py.import("owui")?
                        .call_method1("call", (&account, "GET", path))
                })
                .await?;
            Python::attach(|py| {
                let app = py.import("owui")?;
                let args = (
                    &account,
                    response,
                    &message,
                    body.getattr(py, "call_id")?,
                    answers,
                    app.getattr("ANSWERS")?,
                );
                let checked = app.getattr("_replies")?.call_method1("answers", args)?;
                payload.bind(py).set_item("answers", checked)
            })?;
        }
        io.wait(|py| py.import("owui_link")?.call_method1("ensure", (&account,)))
            .await?;
        let post = Python::attach(|py| OwuiPost::build(py, account, &chat, message, None))?;
        post.submit(&io, &path, payload, |post, reply| {
            let py = reply.py();
            let app = py.import("owui")?;
            let status = (app.getattr("_refused")?, app.getattr("NO_CHAT")?);
            if !super::owui_resolved(
                post.account.bind(py),
                chat.bind(py),
                post.message.bind(py),
                reply,
                post.links.bind(py),
                status,
                &app.getattr("_ok")?,
            )? {
                return Err(PyErr::from_value(
                    app.call_method1("HTTPException", (409, app.getattr("RESOLVED")?))?,
                ));
            }
            Ok(py.None())
        })
        .await
    })
}

#[pyfunction]
fn owui_receive_file(request: Handle, limit: usize, names: (Handle, Handle)) -> PyResult<Task> {
    let (mut incoming, stream) = Python::attach(|py| {
        let app = py.import("owui")?;
        let incoming = OwuiIncoming::new(
            &request.bind(py).getattr("headers")?,
            limit,
            app.getattr("HTTPException")?.unbind(),
            app.getattr("TOO_LARGE")?.unbind(),
            app.getattr("EMPTY_FILE")?.unbind(),
        )?;
        let stream = request
            .bind(py)
            .call_method0("stream")?
            .call_method0("__aiter__")?;
        Ok::<_, PyErr>((incoming, stream.unbind()))
    })?;
    Ok(Task::new(move |io| async move {
        while let Some(chunk) = io.next(&stream).await? {
            Python::attach(|py| incoming.append(chunk.bind(py)))?;
        }
        Python::attach(|py| {
            let app = py.import("owui")?;
            let checks = (
                app.getattr("auth")?.getattr("recheck")?,
                app.getattr("require_delivery")?,
            );
            incoming
                .finish(
                    request.bind(py),
                    checks,
                    (names.0.into_bound(py), names.1.into_bound(py)),
                )?
                .into_py_any(py)
        })
    }))
}

#[pyfunction]
fn owui_wait_file(
    account: Handle,
    request: Handle,
    file: Handle,
    name: Handle,
    image: bool,
    size: usize,
    wait: u64,
) -> PyResult<Task> {
    let job = new_upload(file, name, image, wait)?;
    Ok(Task::new(move |io| async move {
        wait_file(&io, &account, &request, job, size).await
    }))
}

fn new_upload(file: Handle, name: Handle, image: bool, wait: u64) -> PyResult<OwuiUpload> {
    Python::attach(|py| {
        let start = py.import("clock")?.call_method0("NOW")?.extract()?;
        Ok(OwuiUpload::new(file, name, image, start, wait))
    })
}

async fn wait_file(
    io: &Io,
    account: &Handle,
    request: &Handle,
    mut job: OwuiUpload,
    size: usize,
) -> PyResult<Handle> {
    while job.pending() {
        let response = io
            .wait(|py| {
                let path = format!("/api/v1/files/{}/process/status", job.file.bind(py));
                py.import("owui")?
                    .call_method1("call", (account, "GET", path))
            })
            .await?;
        let pending = Python::attach(|py| {
            let app = py.import("owui")?;
            let status = (app.getattr("_refused")?, app.getattr("NO_FILE")?);
            let errors = (
                app.getattr("log")?,
                app.getattr("HTTPException")?,
                app.getattr("FILE_SLOW")?,
            );
            job.receive(
                account.bind(py),
                response.bind(py),
                &app.getattr("clock")?.getattr("NOW")?,
                status,
                &app.getattr("_ok")?,
                errors,
            )
        })?;
        if pending {
            io.wait(|py| {
                py.import("clock")?
                    .call_method1("SLEEP", (py.import("owui")?.getattr("FILE_POLL_SEC")?,))
            })
            .await?;
        }
    }
    let gone = io
        .wait(|py| request.bind(py).call_method0("is_disconnected"))
        .await?;
    Python::attach(|py| {
        if gone.bind(py).is_truthy()? {
            return Ok(py.None());
        }
        let app = py.import("owui")?;
        let checks = (
            app.getattr("auth")?.getattr("recheck")?,
            app.getattr("_row")?,
            app.getattr("log")?,
        );
        let result = job.publish(
            &app.getattr("state")?.getattr("DB")?,
            account.bind(py),
            request.bind(py),
            checks,
            size,
        )?;
        Ok(result.into_any().unbind())
    })
}

type Upload = (usize, Handle, bool, String, Handle);

#[pyfunction]
fn owui_publish_file(account: Handle, request: Handle, upload: Upload) -> Task {
    Task::new(move |io| async move {
        let (size, name, image, path, files) = upload;
        let response = io
            .wait(|py| {
                let app = py.import("owui")?;
                let options = obj!(py,"files"=>files,"timeout"=>app.getattr("UPLOAD_SEC")?);
                app.call_method("call", (&account, "POST", path), Some(&options))
            })
            .await?;
        let (file, wait) = Python::attach(|py| {
            let app = py.import("owui")?;
            let args = (&account, response, app.getattr("TOO_LARGE")?);
            let file = app.getattr("_replies")?.call_method1("upload", args)?;
            Ok::<_, PyErr>((file.unbind(), app.getattr("FILE_WAIT_SEC")?.extract()?))
        })?;
        let job = new_upload(Python::attach(|py| file.clone_ref(py)), name, image, wait)?;
        let result = wait_file(&io, &account, &request, job, size).await;
        let cleanup = Python::attach(|py| match &result {
            Ok(value) => Ok::<_, PyErr>(value.is_none(py)),
            Err(e) => Ok(
                e.matches(py, &py.import("owui")?.getattr("HTTPException")?)?
                    || e.matches(py, &py.import("asyncio")?.getattr("CancelledError")?)?,
            ),
        })?;
        if cleanup {
            io.wait(|py| {
                py.import("owui")?
                    .call_method1("_cleanup_upload", (account, file))
            })
            .await?;
        }
        result
    })
}

#[pyfunction]
fn owui_upload(account: Handle, request: Handle, limit: usize, names: (Handle, Handle)) -> Task {
    Task::new(move |io| async move {
        let incoming = io
            .wait(|py| {
                py.import("owui")?.call_method0("require_delivery")?;
                let receive = owui_receive_file(request.clone_ref(py), limit, names)?;
                py.import("studio_native")?
                    .call_method1("execute", (receive,))
            })
            .await?;
        let published = io
            .wait(|py| {
                let publish = owui_publish_file(account, request, incoming.extract(py)?);
                py.import("studio_native")?
                    .call_method1("execute", (publish,))
            })
            .await?;
        Python::attach(|py| {
            if published.is_none(py) {
                py.import("owui")?
                    .call_method("Response", (), Some(&obj!(py,"status_code"=>204)))
                    .map(Bound::unbind)
            } else {
                Ok(published)
            }
        })
    })
}

#[pyfunction]
fn locked_send(
    _lock: Handle,
    account: Handle,
    body: Handle,
    chat: Handle,
    parent: Handle,
    request: Handle,
) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            py.import("auth")?.call_method1("recheck", (&request,))?;
            py.import("owui")?
                .call_method1("_send_turn", (account, body, chat, parent, request))
        })
        .await
    })
}

#[pyfunction]
fn owui_send_checked(
    account: Handle,
    body: Handle,
    chat: Handle,
    parent: Handle,
    request: Handle,
) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let app = py.import("owui")?;
            if !body.bind(py).getattr("files")?.is_truthy()? {
                return app.call_method1("_send_turn", (account, body, chat, parent, request));
            }
            let lock = app.call_method1("_file_lock", (account.getattr(py, "id")?,))?;
            py.import("studio_native")?.call_method1(
                "within",
                (
                    lock,
                    wrap_pyfunction!(locked_send, py)?,
                    account,
                    body,
                    chat,
                    parent,
                    request,
                ),
            )
        })
        .await
    })
}

#[pyfunction]
fn owui_message(account: Handle, body: Handle, chat: Handle, request: Handle) -> Task {
    Task::new(move |io| async move {
        let result = io
            .wait(|py| {
                let app = py.import("owui")?;
                let parent = if chat.is_none(py) {
                    py.None()
                } else {
                    let missing = app.getattr("NO_CHAT")?;
                    app.call_method1("_owui_id", (&chat, &missing))?;
                    app.call_method1("_owui_id", (body.getattr(py, "parent_id")?, missing))?
                        .unbind()
                };
                app.call_method1("_send", (account, body, &chat, parent, request))
            })
            .await?;
        Python::attach(|py| {
            let result = result.bind(py);
            let message = result.get_item(1)?;
            let out = if chat.is_none(py) {
                obj!(py, "chat_id"=>result.get_item(0)?,"message_id"=>message)
            } else {
                obj!(py, "message_id"=>message,"queued"=>result.get_item(2)?)
            };
            Ok(out.into_any().unbind())
        })
    })
}

pub(crate) fn register_posts(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(owui_upload, m)?)?;
    m.add_function(wrap_pyfunction!(owui_send_checked, m)?)?;
    m.add_function(wrap_pyfunction!(owui_message, m)?)?;
    m.add_function(wrap_pyfunction!(owui_send_turn, m)?)?;
    m.add_function(wrap_pyfunction!(owui_resolve_turn, m)?)?;
    m.add_function(wrap_pyfunction!(owui_publish_file, m)?)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(owui_draft, m)?)?;
    m.add_function(wrap_pyfunction!(owui_receive_file, m)?)?;
    m.add_function(wrap_pyfunction!(owui_wait_file, m)?)?;
    m.add_class::<OwuiPost>()?;
    m.add_class::<OwuiIncoming>()
}
