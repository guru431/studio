//! Публикация хода и вложений Open WebUI. Блокировки остаются у задач asyncio.
use super::{Dict, Obj, Pair, owui_upload_request, owui_upload_too_large};
use crate::bounded_body::BoundedBody;
use pyo3::prelude::*;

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

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<OwuiPost>()?;
    m.add_class::<OwuiIncoming>()
}
