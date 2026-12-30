//! Публикация хода и вложений Open WebUI. Блокировки остаются у задач asyncio.
use super::{
    Dict, Obj, OwuiUpload, Pair, owui_message_request, owui_send_input, owui_upload_request,
    owui_upload_too_large,
};
use crate::async_task::Task;
use crate::bounded_body::BoundedBody;
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyList, PyTuple};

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
        let py = slf.py();
        slf.permit.bind(py).call0()?;
        slf.links.bind(py).call_method1(
            "track",
            (
                slf.account.bind(py),
                slf.chat.as_deref().unwrap_or_default(),
                slf.message.bind(py),
            ),
        )?;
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
        let py = error.py();
        // Even if no reply reached us, the remote server could have taken ownership
        // of a draft. Stop tracking regardless of the database write outcome.
        let cleanup = self.received(py.None().bind(py));
        self.links.bind(py).call_method1(
            "untrack",
            (self.account.bind(py).getattr("id")?, self.message.bind(py)),
        )?;
        cleanup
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

#[pyfunction]
fn owui_draft(
    account: Handle,
    body: Handle,
    chat: Handle,
    parent: Handle,
    request: Handle,
) -> Task {
    Task::new(move |io| async move {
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
            .wait(|py| py.import("owui_link")?.call_method1("ensure", (&account,)))
            .await?;
        let snapshot = io
            .wait(|py| {
                let app = py.import("owui")?;
                let mut calls = Vec::new();
                for path in ["/api/config", "/api/v1/users/user/settings", "/api/models"] {
                    calls.push(app.call_method1("call", (&account, "GET", path))?);
                }
                calls.push(app.call_method1("_chat_files", (&account, &chat, &parent))?);
                for id in body.bind(py).getattr("files")?.try_iter()? {
                    calls.push(app.call_method1("_attachment", (&account, id?))?);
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
                chat.into_bound(py),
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
            (answer, payload, items).into_py_any(py)
        })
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
    let mut job = Python::attach(|py| {
        let start = py.import("clock")?.call_method0("NOW")?.extract()?;
        Ok::<_, PyErr>(OwuiUpload::new(file, name, image, start, wait))
    })?;
    Ok(Task::new(move |io| async move {
        while job.pending() {
            let response = io
                .wait(|py| {
                    let path = format!("/api/v1/files/{}/process/status", job.file.bind(py));
                    py.import("owui")?
                        .call_method1("call", (&account, "GET", path))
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
    }))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(owui_draft, m)?)?;
    m.add_function(wrap_pyfunction!(owui_receive_file, m)?)?;
    m.add_function(wrap_pyfunction!(owui_wait_file, m)?)?;
    m.add_class::<OwuiPost>()?;
    m.add_class::<OwuiIncoming>()
}
