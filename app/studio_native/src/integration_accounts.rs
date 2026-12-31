//! Учётки Open WebUI. Проверки личности до выдачи постоянной сессии и непосредственно перед записью.
use crate::async_task::{Io, Task, Value};
use crate::owui_accounts::owui_account_list;
use crate::owui_login::{
    owui_accept_login, owui_can_connect, owui_login_contact, owui_pin_certificate,
    owui_replace_login,
};
use crate::owui_requests::{owui_disconnect, owui_revoke_refresh};
use crate::owui_store::owui_add_account;
use crate::sqlite::Obj;
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple};

type Identity<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

fn identity<'py>(app: &Bound<'py, PyModule>) -> PyResult<Identity<'py>> {
    Ok((
        app.getattr("_duplicate")?,
        app.getattr("HTTPException")?,
        app.getattr("OTHER_USER")?,
        app.getattr("EXISTS")?,
    ))
}

fn can_connect<'py>(
    py: Python<'py>,
    request: Option<&Obj<'py>>,
    account: &Obj<'py>,
    uid: &Obj<'py>,
    found: &Obj<'py>,
) -> PyResult<()> {
    let app = py.import("owui")?;
    let checks = (
        app.getattr("auth")?.getattr("recheck")?,
        app.getattr("operations")?.getattr("check")?,
        app.getattr("_duplicate")?,
    );
    let issue = (app.getattr("HTTPException")?, app.getattr("EXISTS")?);
    owui_can_connect(
        request,
        uid,
        &account.getattr("base_url")?,
        found,
        checks,
        issue,
    )
}

/// Вызывается внутри _attempt и _errors. Обработчик ошибок TLS получает исходное исключение транспорта.
#[pyfunction]
fn owui_issue_session(
    account: Value,
    uid: Value,
    email: Value,
    password: Value,
    existing: bool,
    known: Value,
) -> Task {
    Task::new(move |io| async move {
        let found = io
            .wait(|py| {
                py.import("owui")?
                    .call_method1("_signin", (&account, email, password))
            })
            .await?;
        let issue = io
            .wait(|py| {
                let app = py.import("owui")?;
                if existing {
                    owui_accept_login(
                        account.bind(py),
                        known.bind(py),
                        found.bind(py),
                        identity(&app)?,
                    )?;
                } else {
                    can_connect(py, None, account.bind(py), uid.bind(py), found.bind(py))?;
                }
                app.call_method1("_session", (&account, found.bind(py).get_item("token")?))
            })
            .await?;
        Python::attach(|py| (account, found, issue).into_py_any(py))
    })
}

// Одновременная смена токенов, повторный вход и отключение учётки используют один asyncio.Lock.
async fn locked<T>(
    io: &Io,
    aid: i64,
    action: impl for<'py> FnOnce(Python<'py>) -> PyResult<T>,
) -> PyResult<T> {
    let lock = Python::attach(|py| {
        let locks = py.import("owui_tokens")?.getattr("LOCKS")?;
        let candidate = py.import("asyncio")?.call_method0("Lock")?;
        locks
            .call_method1("setdefault", (aid, candidate))
            .map(Bound::unbind)
    })?;
    io.wait(|py| lock.bind(py).call_method0("acquire")).await?;
    Python::attach(|py| {
        let result = action(py);
        lock.bind(py).call_method0("release")?;
        result
    })
}

struct Login {
    account: Value,
    found: Py<PyDict>,
    issued: Value,
}

impl Login {
    async fn receive(io: &Io, uid: &Value, aid: Option<i64>, body: Value) -> PyResult<Self> {
        let reply = io
            .wait(|py| {
                let app = py.import("owui")?;
                let email = body.bind(py).getattr("email")?;
                let (account, known, email) = if let Some(aid) = aid {
                    let row = app.call_method1("_row", (uid, aid))?;
                    let read = (app.getattr("_account")?, app.getattr("_who")?);
                    let errors = (app.getattr("HTTPException")?, app.getattr("NEED_EMAIL")?);
                    owui_login_contact(&row, &email, read, errors)?
                } else {
                    let checks = (
                        app.getattr("httpx")?,
                        app.getattr("upstream")?,
                        app.getattr("Account")?,
                    );
                    let errors = (
                        app.getattr("NO_LABEL")?,
                        app.getattr("BAD_URL")?,
                        app.getattr("HTTPS_ONLY")?,
                    );
                    let target = app
                        .getattr("_replies")?
                        .call_method1("candidate", (uid, &body, checks, errors))?;
                    (target, py.None().into_bound(py), email)
                };
                app.call_method1(
                    "_login_flow",
                    (uid, account, body, email, aid.is_some(), known),
                )
            })
            .await?;
        Python::attach(|py| {
            let (account, found, issued) = reply.extract(py)?;
            Ok(Self {
                account,
                found,
                issued,
            })
        })
    }

    fn register(&self, py: Python<'_>, uid: &Value) -> PyResult<i64> {
        let app = py.import("owui")?;
        let tokens = app.getattr("owui_tokens")?;
        let handlers = (
            tokens.getattr("Secret")?,
            app.getattr("security")?.getattr("encrypt")?,
        );
        let cache = (
            tokens.getattr("TOKENS")?.cast_into::<PyDict>()?,
            tokens.getattr("TOKEN_SEC")?.extract()?,
        );
        let db = app.getattr("state")?.getattr("DB")?;
        let now = app.getattr("clock")?.getattr("NOW")?;
        let aid = owui_add_account(
            &db,
            self.account.bind(py),
            self.found.bind(py),
            self.issued.bind(py),
            handlers,
            cache,
            &now,
        )?;
        app.getattr("log")?
            .call_method1("info", ("owui %d: подключена учётке Студии %d", &aid, uid))?;
        aid.extract()
    }

    fn replace(&self, py: Python<'_>, request: &Value) -> PyResult<Option<Value>> {
        let app = py.import("owui")?;
        let db = app.getattr("state")?.getattr("DB")?;
        let credentials = (self.found.bind(py).clone(), self.issued.bind(py).clone());
        let checks = (
            app.getattr("auth")?.getattr("recheck")?,
            app.getattr("operations")?.getattr("check")?,
            app.getattr("_row")?,
            app.getattr("_who")?,
        );
        let services = (
            app.getattr("owui_tokens")?,
            app.getattr("security")?.getattr("encrypt")?,
            app.getattr("clock")?.getattr("NOW")?,
        );
        let old = owui_replace_login(
            &db,
            request.bind(py),
            self.account.bind(py),
            credentials,
            checks,
            identity(&app)?,
            services,
        )?;
        Ok(old.map(Bound::unbind))
    }

    async fn revoke(&self, io: &Io, previous: Option<Value>) -> PyResult<()> {
        io.wait(|py| {
            let id = match previous {
                Some(id) => id.into_bound(py),
                None => self.issued.bind(py).get_item("session_id")?,
            };
            let token = self.found.bind(py).as_any().get_item("token")?;
            py.import("owui")?
                .call_method1("_revoke_issued", (&self.account, id, token))
        })
        .await?;
        Ok(())
    }
}

fn card(py: Python<'_>, uid: &Value, aid: i64) -> PyResult<Value> {
    let app = py.import("owui")?;
    let row = app.call_method1("_row", (uid, aid))?;
    app.call_method1("_out", (row,)).map(Bound::unbind)
}

#[pyfunction]
fn owui_login_account(request: Value, uid: Value, body: Value, aid: Option<i64>) -> Task {
    Task::new(move |io| async move {
        let login = Login::receive(&io, &uid, aid, body).await?;
        let committed = if let Some(aid) = aid {
            locked(&io, aid, |py| login.replace(py, &request)).await
        } else {
            Python::attach(|py| {
                can_connect(
                    py,
                    Some(request.bind(py)),
                    login.account.bind(py),
                    uid.bind(py),
                    login.found.bind(py),
                )?;
                Ok(None)
            })
        };
        let old = match committed {
            Err(e) => {
                let http = Python::attach(|py| {
                    e.value(py)
                        .is_instance(&py.import("owui")?.getattr("HTTPException")?)
                })?;
                if http {
                    login.revoke(&io, None).await?;
                }
                return Err(e);
            }
            Ok(old) => old,
        };
        let aid = if let Some(aid) = aid {
            Python::attach(|py| {
                py.import("owui")?
                    .getattr("log")?
                    .call_method1("info", ("owui %d: вход заново", aid))
                    .map(drop)
            })?;
            if old.is_some() {
                login.revoke(&io, old).await?;
            }
            aid
        } else {
            Python::attach(|py| login.register(py, &uid))?
        };
        Python::attach(|py| card(py, &uid, aid))
    })
}

async fn token_for_revoke(io: &Io, account: &Value, secret: &Value) -> PyResult<Value> {
    let refreshed = io
        .wait(|py| {
            let app = py.import("owui")?;
            let payload =
                owui_revoke_refresh(secret.bind(py), &app.getattr("uuid")?.getattr("uuid4")?)?;
            let prepared = account
                .bind(py)
                .call_method1("refresh", (payload, app.getattr("REVOKE_SEC")?))?;
            let (url, options) = prepared.extract::<(Obj<'_>, Bound<'_, PyDict>)>()?;
            app.getattr("upstream")?
                .call_method("request", (account, "POST", url), Some(&options))
        })
        .await;
    Python::attach(|py| {
        let app = py.import("owui")?;
        match refreshed {
            Ok(reply) if reply.bind(py).getattr("status_code")?.eq(200)? => {
                let body = app
                    .getattr("upstream")?
                    .call_method1("json_body", (reply,))?;
                body.call_method1("get", ("token",)).map(Bound::unbind)
            }
            Ok(_) => Ok(py.None()),
            Err(e)
                if e.matches(py, &app.getattr("upstream")?.getattr("UpstreamRefused")?)?
                    || e.matches(py, &app.getattr("httpx")?.getattr("HTTPError")?)? =>
            {
                Ok(py.None())
            }
            Err(e) => Err(e),
        }
    })
}

#[pyfunction]
fn owui_delete_account(request: Value, uid: Value, aid: i64) -> Task {
    Task::new(move |io| async move {
        let (account, secret, mut token) = locked(&io, aid, |py| {
            let app = py.import("owui")?;
            app.getattr("auth")?.call_method1("recheck", (request,))?;
            let account = app.call_method1("load", (&uid, aid))?;
            let db = app.getattr("state")?.getattr("DB")?;
            let tokens = app.getattr("owui_tokens")?;
            let (secret, token) =
                owui_disconnect(&db, &tokens, &aid.into_bound_py_any(py)?, uid.bind(py))?;
            Ok((account.unbind(), secret.map(Bound::unbind), token.unbind()))
        })
        .await?;
        io.wait(|py| py.import("owui_link")?.call_method1("drop_account", (aid,)))
            .await?;
        if let Some(secret) = secret {
            if Python::attach(|py| token.is_none(py)) {
                token = token_for_revoke(&io, &account, &secret).await?;
            }
            io.wait(|py| {
                py.import("owui")?.call_method1(
                    "_revoke_issued",
                    (account, secret.getattr(py, "session_id")?, token),
                )
            })
            .await?;
        }
        Python::attach(|py| {
            py.import("owui")?
                .getattr("log")?
                .call_method1("info", ("owui %d: удалена", aid))
                .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn owui_drop_user(uid: i64, revoke: bool) -> Task {
    Task::new(move |io| async move {
        let accounts = Python::attach(|py| {
            let app = py.import("owui")?;
            let db = app.getattr("state")?.getattr("DB")?;
            owui_account_list(&db, uid, false, &app.getattr("_account")?)?.extract::<Vec<Value>>()
        })?;
        let mut ids = Vec::with_capacity(accounts.len());
        for account in &accounts {
            let aid = Python::attach(|py| account.bind(py).getattr("id")?.extract::<i64>())?;
            ids.push(aid);
            io.wait(|py| py.import("owui_link")?.call_method1("drop_account", (aid,)))
                .await?;
        }
        if revoke {
            io.wait(|py| {
                let app = py.import("owui")?;
                let tasks = accounts
                    .iter()
                    .map(|account| app.call_method1("_revoke", (account,)))
                    .collect::<PyResult<Vec<_>>>()?;
                app.getattr("asyncio")?
                    .call_method1("gather", PyTuple::new(py, tasks)?)
            })
            .await?;
        }
        for aid in ids {
            locked(&io, aid, |py| {
                py.import("owui_tokens")?
                    .call_method1("forget", (aid,))
                    .map(drop)
            })
            .await?;
        }
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn owui_certify(request: Value, uid: Value, aid: i64, fingerprint: Value) -> Task {
    Task::new(move |io| async move {
        let account = Python::attach(|py| {
            py.import("owui")?
                .call_method1("load", (&uid, aid))
                .map(Bound::unbind)
        })?;
        let certificate = io
            .wait(|py| {
                let app = py.import("owui")?;
                if !account
                    .bind(py)
                    .getattr("base_url")?
                    .extract::<&str>()?
                    .starts_with("https://")
                {
                    return Err(PyErr::from_value(
                        app.call_method1("HTTPException", (422, app.getattr("NO_CERT")?))?,
                    ));
                }
                app.call_method1("_confirm", (&account, fingerprint))
            })
            .await?;
        io.wait(|py| {
            let app = py.import("owui")?;
            let db = app.getattr("state")?.getattr("DB")?;
            let checks = (
                app.getattr("auth")?.getattr("recheck")?,
                app.getattr("operations")?.getattr("check")?,
                app.getattr("_row")?,
            );
            owui_pin_certificate(
                &db,
                request.bind(py),
                account.bind(py),
                certificate.bind(py),
                checks,
            )?;
            app.getattr("log")?
                .call_method1("info", ("owui %d: принят новый сертификат", aid))?;
            let current = app.call_method1("load", (&uid, aid))?;
            app.getattr("owui_link")?
                .call_method1("restart_account", (current,))
        })
        .await?;
        Python::attach(|py| card(py, &uid, aid))
    })
}

#[pyfunction]
fn check_first(_errors: Value, account: Value, digest: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            py.import("owui")?
                .call_method1("_config_trusting", (account, digest))
        })
        .await
    })
}

#[pyfunction]
fn issue_checked(
    _errors: Value,
    mut account: Value,
    uid: Value,
    email: Value,
    body: Value,
    existing: bool,
    known: Value,
) -> Task {
    Task::new(move |io| async move {
        if existing {
            account = io
                .wait(|py| {
                    py.import("owui")?
                        .call_method1("_config_trusting", (&account, py.None()))
                })
                .await?;
        }
        io.wait(|py| {
            let issue = owui_issue_session(
                account,
                uid,
                email,
                body.getattr(py, "password")?,
                existing,
                known,
            );
            py.import("studio_native")?
                .call_method1("execute", (issue,))
        })
        .await
    })
}

#[pyfunction]
fn owui_authenticate(
    uid: Value,
    mut account: Value,
    body: Value,
    email: Value,
    existing: bool,
    known: Value,
) -> Task {
    Task::new(move |io| async move {
        // Подтверждение сертификата нового подключения предшествует запросу с паролем.
        if !existing {
            account = io
                .wait(|py| {
                    let context = py.import("owui")?.call_method1("_errors", (&account,))?;
                    let digest = body.getattr(py, "cert_sha256")?;
                    py.import("studio_native")?.call_method1(
                        "within",
                        (
                            context,
                            wrap_pyfunction!(check_first, py)?,
                            &account,
                            digest,
                        ),
                    )
                })
                .await?;
        }
        io.wait(|py| {
            let context = py.import("owui")?.call_method1("_errors", (&account,))?;
            py.import("studio_native")?.call_method1(
                "within",
                (
                    context,
                    wrap_pyfunction!(issue_checked, py)?,
                    account,
                    uid,
                    email,
                    body,
                    existing,
                    known,
                ),
            )
        })
        .await
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(owui_authenticate, m)?)?;
    m.add_function(wrap_pyfunction!(owui_issue_session, m)?)?;
    m.add_function(wrap_pyfunction!(owui_login_account, m)?)?;
    m.add_function(wrap_pyfunction!(owui_delete_account, m)?)?;
    m.add_function(wrap_pyfunction!(owui_drop_user, m)?)?;
    m.add_function(wrap_pyfunction!(owui_certify, m)?)?;
    Ok(())
}
