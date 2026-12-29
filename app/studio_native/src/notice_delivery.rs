//! Уведомления. Проверка подписки и подготовка одного запроса сразу перед отправкой.
use crate::delivery_settings::push_request;
use crate::device_updates::{notify_expire_endpoint, notify_live_session};
use crate::notification_store::{notify_device, notify_payload, notify_save, notify_subscribers};
use crate::sqlite::Obj;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict};
use std::collections::VecDeque;

type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Dict<'py> = Bound<'py, PyDict>;
type Post<'py> = (Obj<'py>, Dict<'py>, Obj<'py>);

/// RFC 8291, RFC 8188. HKDF and AES-GCM are provided by cryptography.
#[pyfunction]
fn push_record<'py>(
    payload: &[u8],
    public: &[u8],
    sender: &[u8],
    keys: Pair<'py>,
    salt: &Bound<'py, PyBytes>,
    size: u32,
    primitives: Triple<'py>,
) -> PyResult<Bound<'py, PyBytes>> {
    let py = salt.py();
    let (auth, shared) = keys;
    let (hkdf, sha256, aes) = primitives;
    let length =
        u8::try_from(sender.len()).map_err(|_| PyValueError::new_err("invalid key size"))?;
    let derive = |input: &Obj<'py>, salt: &Obj<'py>, info: &[u8], n: usize| {
        hkdf.call1((&sha256, n, salt, PyBytes::new(py, info)))?
            .call_method1("derive", (input,))
    };
    let info = [&b"WebPush: info\0"[..], public, sender].concat();
    let ikm = derive(&shared, &auth, &info, 32)?;
    let key = derive(&ikm, salt.as_any(), b"Content-Encoding: aes128gcm\0", 16)?;
    let nonce = derive(&ikm, salt.as_any(), b"Content-Encoding: nonce\0", 12)?;
    let message = [payload, &[2]].concat();
    let sealed = aes
        .call1((key,))?
        .call_method1("encrypt", (nonce, PyBytes::new(py, &message), py.None()))?;
    let body = sealed.cast::<PyBytes>()?.as_bytes();
    let record = [
        salt.as_bytes(),
        &size.to_be_bytes(),
        &[length],
        sender,
        body,
    ]
    .concat();
    Ok(PyBytes::new(py, &record))
}

#[pyclass(module = "studio_native._core")]
struct PushDelivery {
    uid: i64,
    remaining: VecDeque<Py<PyAny>>,
    fallback: String,
    ttl: u64,
}

#[pymethods]
impl PushDelivery {
    #[new]
    fn new(
        db: &Obj<'_>,
        uid: i64,
        now: f64,
        skip: &Obj<'_>,
        fallback: String,
        ttl: u64,
    ) -> PyResult<Self> {
        let rows = notify_subscribers(db, uid, now, skip)?;
        Ok(Self {
            uid,
            remaining: rows.into_iter().map(Bound::unbind).collect(),
            fallback,
            ttl,
        })
    }

    fn next_post<'py>(
        &mut self,
        db: &Obj<'py>,
        content: Pair<'py>,
        href: &Obj<'py>,
        tag: &Obj<'py>,
        hooks: Triple<'py>,
    ) -> PyResult<Option<Post<'py>>> {
        let (now, sign, encrypt) = hooks;
        while let Some(row) = self.remaining.pop_front() {
            let row = row.bind(db.py());
            if let Some(payload) =
                notify_payload(db, row, &now, content.clone(), &self.fallback, href, tag)?
            {
                return push_request(row, &payload, self.ttl, &sign, &encrypt).map(Some);
            }
        }
        Ok(None)
    }

    fn delivered<'py>(
        &self,
        db: &Obj<'py>,
        endpoint: &Obj<'py>,
        status: u16,
        log: &Obj<'py>,
    ) -> PyResult<()> {
        match status {
            404 | 410 => {
                notify_expire_endpoint(db, endpoint)?;
                log.call_method1(
                    "info",
                    (
                        "пользователь %d: подписка push снята службой (%d)",
                        self.uid,
                        status,
                    ),
                )?;
            }
            200..=299 => {}
            _ => {
                log.call_method1("warning", ("push: ответ %d", status))?;
            }
        }
        Ok(())
    }
}

#[pyfunction]
fn ntfy_save_device<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    digest: &Obj<'py>,
    body: &Obj<'py>,
    now: &Obj<'py>,
    default_server: &Obj<'py>,
    hooks: Triple<'py>,
) -> PyResult<Option<Dict<'py>>> {
    if notify_live_session(db, digest, uid, now)?.is_none() {
        return Ok(None);
    }
    let (check, encrypt, language) = hooks;
    let server = check
        .call1((body.getattr("server")?,))?
        .extract::<String>()?;
    let user = uid.extract()?;
    notify_save(db, user, digest, &server, body, &encrypt, &language)?;
    notify_device(db, user, digest, default_server).map(Some)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<PushDelivery>()?;
    m.add_function(wrap_pyfunction!(push_record, m)?)?;
    m.add_function(wrap_pyfunction!(ntfy_save_device, m)?)?;
    Ok(())
}
