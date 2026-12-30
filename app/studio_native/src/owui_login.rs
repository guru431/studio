//! Параллельные входы Open WebUI и фиксация новой пары токенов после ожидания.
use crate::{
    owui_accounts::{owui_cert_set, owui_login_identity},
    owui_delivery::owui_attempt_finished,
    owui_requests::{owui_login_conflict, owui_optional_secret, owui_refreshed},
    owui_session::owui_attempt,
    owui_store::owui_restore_session,
    sqlite::Obj,
};
use pyo3::prelude::*;
use pyo3::types::PyDict;

type Dict<'py> = Bound<'py, PyDict>;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

#[pyclass]
struct OwuiAttempt {
    history: Py<PyDict>,
    uid: Py<PyAny>,
    clock: Py<PyAny>,
    window: f64,
    limit: usize,
    locked: Py<PyAny>,
    http: Py<PyAny>,
    log: Py<PyAny>,
    stamp: Option<Py<PyAny>>,
}

#[pymethods]
impl OwuiAttempt {
    #[new]
    fn new(
        history: Py<PyDict>,
        uid: Py<PyAny>,
        clock: Py<PyAny>,
        policy: (f64, usize, Py<PyAny>),
        http: Py<PyAny>,
        log: Py<PyAny>,
    ) -> Self {
        let (window, limit, locked) = policy;
        Self {
            history,
            uid,
            clock,
            window,
            limit,
            locked,
            http,
            log,
            stamp: None,
        }
    }

    fn __enter__(&mut self, py: Python<'_>) -> PyResult<()> {
        let history = self.history.bind(py);
        let uid = self.uid.bind(py);
        let now = self.clock.bind(py).call0()?;
        if !owui_attempt(history, uid, now.extract()?, self.window, self.limit)? {
            let count = history.as_any().get_item(uid)?.len()?;
            self.log.bind(py).call_method1(
                "warning",
                (
                    "пользователь %d: вход в Open WebUI на паузе, неудач %d",
                    uid,
                    count,
                ),
            )?;
            return Err(PyErr::from_value(
                self.http.bind(py).call1((429, self.locked.bind(py)))?,
            ));
        }
        self.stamp = Some(now.unbind());
        Ok(())
    }

    fn __exit__(
        &mut self,
        py: Python<'_>,
        _kind: &Obj<'_>,
        value: &Obj<'_>,
        _trace: &Obj<'_>,
    ) -> PyResult<()> {
        let Some(now) = self.stamp.take() else {
            return Ok(());
        };
        let uid = self.uid.bind(py);
        // Ошибки сети, отмена и повторная привязка освобождают место.
        // В окне остаются только неверные учётные данные и незавершённые попытки.
        let failed = value.is_instance(self.http.bind(py))?
            && value.getattr("detail")?.cast::<PyDict>().is_ok_and(|d| {
                d.get_item("code")
                    .ok()
                    .flatten()
                    .is_some_and(|v| v.eq("owui_login").unwrap_or(false))
            });
        owui_attempt_finished(self.history.bind(py), uid, now.bind(py), failed)?;
        if failed {
            self.log
                .bind(py)
                .call_method1("info", ("пользователь %d: вход в Open WebUI отклонён", uid))?;
        }
        Ok(())
    }
}

fn accept(request: &Obj<'_>, uid: &Obj<'_>, recheck: &Obj<'_>, check: &Obj<'_>) -> PyResult<()> {
    recheck.call1((request,))?;
    check.call1((uid,))?;
    Ok(())
}

#[pyfunction]
pub(crate) fn owui_can_connect<'py>(
    request: Option<&Obj<'py>>,
    uid: &Obj<'py>,
    base: &Obj<'py>,
    found: &Obj<'py>,
    checks: Triple<'py>,
    issue: Pair<'py>,
) -> PyResult<()> {
    let (recheck, check, duplicate) = checks;
    if let Some(request) = request {
        accept(request, uid, &recheck, &check)?;
    }
    if duplicate
        .call1((uid, base, found.get_item("id")?))?
        .is_truthy()?
    {
        return Err(PyErr::from_value(issue.0.call1((409, issue.1))?));
    }
    Ok(())
}

#[pyfunction]
pub(crate) fn owui_login_contact<'py>(
    row: &Obj<'py>,
    email: &Obj<'py>,
    read: Pair<'py>,
    issue: Pair<'py>,
) -> PyResult<Triple<'py>> {
    let acc = read.0.call1((row,))?;
    let who = read.1.call1((row,))?.cast_into::<PyDict>()?;
    let (known, email) = owui_login_identity(&who, email)?;
    if !email.is_truthy()? {
        return Err(PyErr::from_value(issue.0.call1((422, issue.1))?));
    }
    Ok((acc, known, email))
}

#[pyfunction]
pub(crate) fn owui_accept_login<'py>(
    acc: &Obj<'py>,
    known: &Obj<'py>,
    found: &Obj<'py>,
    checks: Four<'py>,
) -> PyResult<()> {
    let (duplicate, http, other, exists) = checks;
    let issue = match owui_login_conflict(acc, known, found, &duplicate)? {
        Some("other") => other,
        Some("exists") => exists,
        _ => return Ok(()),
    };
    Err(PyErr::from_value(http.call1((409, issue))?))
}

#[pyfunction]
pub(crate) fn owui_replace_login<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    acc: &Obj<'py>,
    credentials: (Dict<'py>, Obj<'py>),
    checks: Four<'py>,
    identity: Four<'py>,
    services: Triple<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let (recheck, check, row, who) = checks;
    let (found, issue) = credentials;
    let (tokens, encrypt, clock) = services;
    let uid = acc.getattr("user_id")?;
    let aid = acc.getattr("id")?;
    accept(request, &uid, &recheck, &check)?;
    // Владелец мог за это время удалить учётку или повторно войти с другого устройства.
    let known = who
        .call1((row.call1((uid, &aid))?,))?
        .call_method1("get", ("owui_user_id",))?;
    owui_accept_login(acc, &known, &found, identity)?;
    let previous = owui_optional_secret(&tokens, &aid)?
        .map(|s| s.getattr("session_id"))
        .transpose()?;
    let handlers = (
        tokens.getattr("Secret")?,
        tokens.getattr("save")?,
        encrypt,
        clock,
    );
    let cache = (
        tokens.getattr("TOKENS")?.cast_into::<PyDict>()?,
        tokens.getattr("TOKEN_SEC")?.extract()?,
    );
    owui_restore_session(db, acc, &known, &found, &issue, handlers, cache)?;
    if let Some(id) = previous {
        if id.is_truthy()? && id.ne(issue.get_item("session_id")?)? {
            return Ok(Some(id));
        }
    }
    Ok(None)
}

#[pyfunction]
pub(crate) fn owui_pin_certificate<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    acc: &Obj<'py>,
    pem: &Obj<'py>,
    checks: Triple<'py>,
) -> PyResult<()> {
    let (recheck, check, row) = checks;
    let uid = acc.getattr("user_id")?;
    let aid = acc.getattr("id")?;
    accept(request, &uid, &recheck, &check)?;
    row.call1((&uid, &aid))?;
    owui_cert_set(db, pem, &aid, &uid)
}

#[pyfunction]
pub(crate) fn owui_refresh_result<'py>(
    db: &Obj<'py>,
    target: Pair<'py>,
    response: &Obj<'py>,
    read: &Obj<'py>,
    handlers: Triple<'py>,
    cache: (Dict<'py>, f64),
    errors: Four<'py>,
) -> PyResult<Obj<'py>> {
    let (aid, session) = target;
    let (reject, unavailable, relogin, log) = errors;
    match owui_refreshed(db, &aid, &session, response, read, handlers, cache)? {
        ("rejected", _) => Err(PyErr::from_value(reject.call1((aid, "сессия отвергнута"))?)),
        ("unavailable", _) => {
            let code = response.getattr("status_code")?;
            log.call_method1(
                "warning",
                ("owui %s: обновление отвечено кодом %s", aid, &code),
            )?;
            Err(PyErr::from_value(unavailable.call1((code,))?))
        }
        (_, None) => Err(PyErr::from_value(relogin.call0()?)),
        (_, Some(token)) => Ok(token),
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<OwuiAttempt>()?;
    m.add_function(wrap_pyfunction!(owui_can_connect, m)?)?;
    m.add_function(wrap_pyfunction!(owui_login_contact, m)?)?;
    m.add_function(wrap_pyfunction!(owui_accept_login, m)?)?;
    m.add_function(wrap_pyfunction!(owui_replace_login, m)?)?;
    m.add_function(wrap_pyfunction!(owui_pin_certificate, m)?)?;
    m.add_function(wrap_pyfunction!(owui_refresh_result, m)?)?;
    Ok(())
}
