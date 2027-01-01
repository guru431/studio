//! Уведомления. Проверка подписки и подготовка одного запроса сразу перед отправкой.
use crate::device_updates::{notify_expire_endpoint, notify_live_session};
use crate::notification_store::{notify_device, notify_payload, notify_save, notify_subscribers};
use crate::sqlite::Obj;
use crate::{
    async_task::{Task, Value},
    delivery_rules::ntfy_issue,
    delivery_settings::{notification_failures, ntfy_request, push_request},
    owner_lists::ntfy_devices,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyTuple;
use pyo3::types::{PyBytes, PyDict};
use std::collections::VecDeque;

type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Dict<'py> = Bound<'py, PyDict>;
type Post<'py> = (Obj<'py>, Dict<'py>, Obj<'py>);

/// RFC 8291, RFC 8188. HKDF and AES-GCM are provided by cryptography.
#[pyfunction]
pub(super) fn push_record<'py>(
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
pub(super) fn ntfy_save_device<'py>(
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

#[pyfunction]
fn push_send(
    py: Python<'_>,
    uid: i64,
    body: Value,
    href: Value,
    tag: Value,
    title: Value,
    skip: Value,
) -> PyResult<Task> {
    let push = py.import("push")?;
    let mut delivery = PushDelivery::new(
        &py.import("state")?.getattr("DB")?,
        uid,
        py.import("clock")?.call_method0("NOW")?.extract()?,
        skip.bind(py),
        py.import("ntfy")?
            .getattr("LANGS")?
            .get_item(0)?
            .extract()?,
        push.getattr("TTL_SEC")?.extract()?,
    )?;
    Ok(Task::new(move |io| async move {
        loop {
            let post = Python::attach(|py| -> PyResult<_> {
                let push = py.import("push")?;
                let db = py.import("state")?.getattr("DB")?;
                Ok(delivery
                    .next_post(
                        &db,
                        (title.bind(py).clone(), body.bind(py).clone()),
                        href.bind(py),
                        tag.bind(py),
                        (
                            py.import("clock")?.getattr("NOW")?,
                            push.getattr("vapid_header")?,
                            push.getattr("encrypt")?,
                        ),
                    )?
                    .map(|(endpoint, headers, content)| {
                        (endpoint.unbind(), headers.unbind(), content.unbind())
                    }))
            })?;
            let Some((endpoint, headers, content)) = post else {
                return Ok(Python::attach(|py| py.None()));
            };
            let reply = io
                .wait(|py| {
                    py.import("state")?.getattr("HTTP")?.call_method(
                        "post",
                        (&endpoint,),
                        Some(&obj!(py,"content"=>content,"headers"=>headers)),
                    )
                })
                .await;
            Python::attach(|py| {
                let log = py.import("push")?.getattr("log")?;
                match reply {
                    Ok(response) => delivery.delivered(
                        &py.import("state")?.getattr("DB")?,
                        endpoint.bind(py),
                        response.getattr(py, "status_code")?.extract(py)?,
                        &log,
                    ),
                    Err(e) if e.is_instance(py, &py.import("httpx")?.getattr("HTTPError")?) => {
                        log.call_method1("warning", ("push: сбой сети",))?;
                        Ok(())
                    }
                    Err(e) => Err(e),
                }
            })?;
        }
    }))
}

fn refuse<T>(py: Python<'_>, status: u16, code: &str, message: &str) -> PyResult<T> {
    let detail = obj!(py, "code"=>code,"message"=>message);
    Err(PyErr::from_value(
        py.import("ntfy")?
            .call_method1("HTTPException", (status, detail))?,
    ))
}

#[pyfunction]
fn ntfy_send(row: Value, body: Value, href: String, title: Value) -> Task {
    Task::new(move |io| async move {
        let sent = io
            .wait(|py| {
                let ntfy = py.import("ntfy")?;
                let row = row.bind(py);
                let (url, headers, fields) = ntfy_request(
                    row,
                    title.bind(py),
                    body.bind(py),
                    py.import("state")?
                        .getattr("CFG")?
                        .getattr("origin")?
                        .extract()?,
                    &href,
                    ntfy.getattr("LANGS")?.get_item(0)?.extract()?,
                    &py.import("security")?.getattr("decrypt")?,
                )?;
                let owner = ntfy.call_method(
                    "SimpleNamespace",
                    (),
                    Some(&obj!(py,"id"=>row.get_item("user_id")?)),
                )?;
                py.import("upstream")?.call_method(
                    "request",
                    (owner, "POST", url),
                    Some(&obj!(py,
                "keyless"=>true,"headers"=>headers,"timeout"=>10,"json"=>fields)),
                )
            })
            .await;
        Python::attach(|py| {
            let ntfy = py.import("ntfy")?;
            let response = match sent {
                Ok(reply) => reply,
                Err(e) if e.is_instance(py, &ntfy.getattr("InvalidToken")?) => {
                    return refuse(
                        py,
                        409,
                        "ntfy_token",
                        "токен ntfy не удалось расшифровать — введите его заново",
                    );
                }
                Err(e)
                    if e.is_instance(py, &py.import("upstream")?.getattr("UpstreamRefused")?) =>
                {
                    return refuse(
                        py,
                        422,
                        "ntfy_server",
                        "сервер ntfy недоступен по списку разрешённых адресов",
                    );
                }
                Err(e) if e.is_instance(py, &py.import("httpx")?.getattr("HTTPError")?) => {
                    return refuse(py, 502, "ntfy_network", "не удалось связаться с ntfy");
                }
                Err(e) => return Err(e),
            };
            let status = response.getattr(py, "status_code")?.extract(py)?;
            if let Some(words) = ntfy_issue(status) {
                ntfy.getattr("log")?.call_method1(
                    "warning",
                    (
                        "пользователь %d: ntfy ответ %d",
                        row.bind(py).get_item("user_id")?,
                        status,
                    ),
                )?;
                return refuse(py, 502, "ntfy_delivery", words);
            }
            Ok(py.None())
        })
    })
}

#[pyfunction]
fn ntfy_notify(
    uid: i64,
    body: Value,
    href: Value,
    title: Value,
    test: bool,
    digest: Value,
    skip: Value,
) -> Task {
    Task::new(move |io| async move {
        let results = io
            .wait(|py| {
                let Some(targets) = ntfy_devices(
                    &py.import("state")?.getattr("DB")?,
                    uid,
                    py.import("clock")?.call_method0("NOW")?.extract()?,
                    test,
                    digest.bind(py),
                    skip.bind(py),
                )?
                else {
                    return refuse(
                        py,
                        409,
                        "ntfy_settings",
                        "сначала сохраните настройки ntfy на этом устройстве",
                    );
                };
                let send = py.import("ntfy")?.getattr("_send")?;
                let calls = targets
                    .iter()
                    .map(|row| send.call1((row, &body, &href, &title)))
                    .collect::<PyResult<Vec<_>>>()?;
                py.import("asyncio")?.call_method(
                    "gather",
                    PyTuple::new(py, calls)?,
                    Some(&obj!(py,"return_exceptions"=>true)),
                )
            })
            .await?;
        Python::attach(|py| {
            for (_, name) in notification_failures(results.bind(py), test)? {
                py.import("ntfy")?
                    .getattr("log")?
                    .call_method1("warning", ("пользователь %d: ntfy сбой (%s)", uid, name))?;
            }
            Ok(py.None())
        })
    })
}

#[pyfunction]
pub(super) fn notify_channels(
    uid: i64,
    body: Value,
    href: Value,
    tag: Value,
    title: Value,
    skip: Value,
) -> Task {
    Task::new(move |io| async move {
        let results = io
            .wait(|py| {
                let options = obj!(py,"title"=>title,"skip"=>skip);
                let web = py.import("push")?.call_method(
                    "notify",
                    (uid, &body, &href, tag),
                    Some(&options),
                )?;
                let ntfy =
                    py.import("ntfy")?
                        .call_method("notify", (uid, body, href), Some(&options))?;
                py.import("asyncio")?.call_method(
                    "gather",
                    (web, ntfy),
                    Some(&obj!(py,"return_exceptions"=>true)),
                )
            })
            .await?;
        Python::attach(|py| {
            for (index, name) in notification_failures(results.bind(py), false)? {
                py.import("push")?
                    .getattr("log")?
                    .call_method1("warning", ("%s: сбой (%s)", ["push", "ntfy"][index], name))?;
            }
            Ok(py.None())
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(push_send, m)?)?;
    m.add_function(wrap_pyfunction!(ntfy_send, m)?)?;
    m.add_function(wrap_pyfunction!(ntfy_notify, m)?)?;
    m.add_function(wrap_pyfunction!(notify_channels, m)?)?;
    m.add_class::<PushDelivery>()?;
    m.add_function(wrap_pyfunction!(push_record, m)?)?;
    m.add_function(wrap_pyfunction!(ntfy_save_device, m)?)?;
    Ok(())
}
