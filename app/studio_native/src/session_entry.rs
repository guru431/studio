//! Вход, дополнительное подтверждение и привязка ключей с обязательной проверкой владельца.
use crate::{
    agent_json::{default_json, json_decode},
    async_task::{Task, Value},
    identity_records::{authenticator_login, authenticator_record, mail_recipient},
    login_store::{login_confirm_finish, login_confirm_prepare, login_success},
    session_checks::{passkey_register, session_gate},
    session_rules::{session_cache, session_requires_guard},
    session_state::login_delay,
    sqlite::Obj,
};
use pyo3::exceptions::{PyRecursionError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString, PyTuple};

type Dict<'py> = Bound<'py, PyDict>;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Setup<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Admission<'py> = (
    u16,
    Option<Obj<'py>>,
    Option<Obj<'py>>,
    Option<Obj<'py>>,
    bool,
);
type Attempt<'py> = (Bound<'py, PyTuple>, i64, Obj<'py>, Obj<'py>);

// Резервируем попытку до обращения к LDAP или локальной проверки в потоке.
// После ожидания сверяем прежний хеш и ту же сессию. Пароль здесь не хранится.
#[pyclass(module = "studio_native._core", frozen)]
pub(super) struct PasswordConfirmation {
    uid: i64,
    digest: Py<PyAny>,
    what: Py<PyAny>,
    #[pyo3(get)]
    pub(super) row: Py<PyAny>,
    #[pyo3(get)]
    pub(super) attempt: i64,
    key: Py<PyTuple>,
    stored: Py<PyAny>,
}

#[pymethods]
impl PasswordConfirmation {
    #[new]
    pub(super) fn new<'py>(
        db: &Obj<'py>,
        uid: i64,
        password: &Obj<'py>,
        context: Pair<'py>,
        settings: (u64, Obj<'py>),
        hooks: Four<'py>,
        errors: Pair<'py>,
    ) -> PyResult<Self> {
        let (digest, what) = context;
        let (log, exception) = errors;
        let py = db.py();
        let (status, fields) =
            session_password_start(db, uid, password, &digest, settings.0, &settings.1, hooks)?;
        let Some((key, attempt, row, stored)) = fields else {
            let detail = if status == 422 {
                obj!(py,"code"=>"password","message"=>"Введите пароль учётки")
            } else {
                log.call_method1("warning", ("пользователь %d: %s — пауза", uid, what))?;
                obj!(py,"code"=>"locked","message"=>"слишком много попыток — подождите 15 минут")
            };
            return Err(PyErr::from_value(exception.call1((status, detail))?));
        };
        Ok(Self {
            uid,
            digest: digest.unbind(),
            what: what.unbind(),
            row: row.unbind(),
            attempt,
            key: key.unbind(),
            stored: stored.unbind(),
        })
    }

    pub(super) fn finish<'py>(
        &self,
        db: &Obj<'py>,
        confirmed: bool,
        message: &Obj<'py>,
        hooks: Triple<'py>,
        errors: Pair<'py>,
    ) -> PyResult<Obj<'py>> {
        let py = db.py();
        let (log, exception) = errors;
        let stored = self.stored.bind(py);
        let fields = (
            stored.clone(),
            self.attempt.into_pyobject(py)?.into_any(),
            self.key.bind(py).clone().into_any(),
        );
        let status =
            session_password_finish(db, self.uid, self.digest.bind(py), confirmed, fields, hooks)?;
        let detail = match status {
            200 => return Ok(stored.clone()),
            403 => {
                log.call_method1(
                    "warning",
                    (
                        "пользователь %d: %s — неверный пароль",
                        self.uid,
                        self.what.bind(py),
                    ),
                )?;
                obj!(py,"code"=>"password","message"=>message)
            }
            _ => obj!(py,"code"=>"login","message"=>"нужен вход"),
        };
        Err(PyErr::from_value(exception.call1((status, detail))?))
    }
}

#[pyfunction]
pub(super) fn session_rehash(row: &Obj<'_>, ok: bool, needed: &Obj<'_>) -> PyResult<bool> {
    Ok(ok
        && row.is_truthy()?
        && !row.get_item("ldap_guid")?.is_truthy()?
        && needed.call1((row.get_item("pw_hash")?,))?.is_truthy()?)
}

#[pyfunction]
pub(super) fn session_checked_login<'py>(
    db: &Obj<'py>,
    row: &Obj<'py>,
    attempts: &Dict<'py>,
    verified: (bool, Obj<'py>),
    identity: Triple<'py>,
    limits: (u64, u64),
    actions: Triple<'py>,
) -> PyResult<(Option<Obj<'py>>, u64)> {
    let (ok, updated) = verified;
    let (name, ip, source) = identity;
    let (bucket, record, failures) = actions;
    if ok && row.is_truthy()? {
        if let Some(uid) = login_success(db, row, &updated, &bucket, &name, &ip, attempts)? {
            return Ok((Some(uid), 0));
        }
    }
    let delay = session_login_failure(row, ok, &source, &ip, &name, limits, (record, failures))?;
    Ok((None, delay))
}

#[pyfunction]
pub(super) fn session_admin<'py>(request: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    let state = request.getattr("state")?;
    if !state.hasattr("user")? {
        return Ok(None);
    }
    let user = state.getattr("user")?;
    if user.is_none() || !user.getattr("is_admin")?.is_truthy()? {
        return Ok(None);
    }
    state.setattr("admin_required", true)?;
    Ok(Some(user))
}

#[pyfunction]
fn session_admit<'py>(
    request: &Obj<'py>,
    live: Option<Four<'py>>,
    settings: Four<'py>,
    checks: Four<'py>,
    response: &Obj<'py>,
) -> PyResult<Admission<'py>> {
    let py = request.py();
    let (status, user, digest, renewed) = if let Some((user, csrf, renewed, screen)) = live {
        let renewed = renewed.is_truthy()?;
        let (status, digest) = session_gate(
            request,
            &user.getattr("id")?,
            &csrf,
            screen.is_truthy()?,
            settings,
            checks,
        )?;
        if status == 200 {
            let state = request.getattr("state")?;
            state.setattr("user", &user)?;
            state.setattr("csrf", csrf)?;
            state.setattr("locked", screen)?;
            state.setattr("digest", &digest)?;
            return Ok((status, None, Some(user), digest, renewed));
        }
        (status, Some(user), digest, renewed)
    } else {
        (401, None, None, false)
    };
    let (code, message) = match status {
        403 => ("csrf", "обновите страницу"),
        428 => ("email_required", "Подтвердите почту учётной записи"),
        423 => ("screen_locked", "студия заперта"),
        _ => ("login", "нужен вход"),
    };
    let options = obj!(py,"status_code"=>status);
    if matches!(status, 423 | 428) {
        options.set_item("headers", obj!(py,"Cache-Control"=>"no-store"))?;
    }
    let content = obj!(py,"detail"=>obj!(py,"code"=>code,"message"=>message));
    let error = response.call((content,), Some(&options))?;
    Ok((status, Some(error), user, digest, renewed))
}

#[pyfunction]
fn session_password_start<'py>(
    db: &Obj<'py>,
    uid: i64,
    password: &Obj<'py>,
    digest: &Obj<'py>,
    limit: u64,
    dummy: &Obj<'py>,
    hooks: Four<'py>,
) -> PyResult<(u16, Option<Attempt<'py>>)> {
    if !password.is_truthy()? {
        return Ok((422, None));
    }
    let (locked, failures, bucket, now) = hooks;
    let key = ("pw", uid, digest).into_pyobject(db.py())?;
    if locked.call1((&key,))?.is_truthy()? || failures.call1((uid,))?.ge(limit)? {
        return Ok((429, None));
    }
    let (attempt, row) = login_confirm_prepare(db, uid, &key, &bucket, &now)?;
    let stored = if row.is_truthy()? {
        row.get_item("pw_hash")?
    } else {
        dummy.clone()
    };
    Ok((200, Some((key, attempt, row, stored))))
}

#[pyfunction]
fn session_password_finish<'py>(
    db: &Obj<'py>,
    uid: i64,
    digest: &Obj<'py>,
    confirmed: bool,
    fields: Triple<'py>,
    hooks: Triple<'py>,
) -> PyResult<u16> {
    let (stored, attempt, key) = fields;
    let (valid, now, bucket) = hooks;
    if !confirmed || !valid.call1((uid, stored))?.is_truthy()? {
        return Ok(403);
    }
    let live = login_confirm_finish(
        db,
        uid,
        digest,
        &attempt,
        now.call0()?.extract()?,
        &key,
        &bucket,
    )?;
    Ok(if live { 200 } else { 401 })
}

#[pyfunction]
pub(super) fn session_login_response<'py>(
    uid: i64,
    next_: &Obj<'py>,
    as_json: bool,
    value: &Obj<'py>,
    routes: Pair<'py>,
    factories: Pair<'py>,
    cookies: Pair<'py>,
) -> PyResult<Obj<'py>> {
    let py = value.py();
    let (has_email, login_target) = routes;
    let target = if has_email.call1((uid,))?.is_truthy()? {
        login_target.call1((next_,))?
    } else {
        PyString::new(py, "/account/email").into_any()
    };
    let opts = obj!(py,"headers"=>obj!(py,"Cache-Control"=>"no-store"));
    let response = if as_json {
        factories.0.call((obj!(py,"next"=>target),), Some(&opts))?
    } else {
        opts.set_item("status_code", 303)?;
        factories.1.call((target,), Some(&opts))?
    };
    cookies.0.call1((&response, value))?;
    cookies.1.call1((&response,))?;
    Ok(response)
}

#[pyfunction]
pub(super) fn session_login_failure<'py>(
    row: &Obj<'py>,
    ok: bool,
    source: &Obj<'py>,
    ip: &Obj<'py>,
    name: &Obj<'py>,
    limits: (u64, u64),
    hooks: Pair<'py>,
) -> PyResult<u64> {
    let (record, failures) = hooks;
    if !row.is_none() && !ok {
        record.call(
            (row.get_item("id")?, "login_fail"),
            Some(&obj!(row.py(),"detail"=>source,"ip"=>ip)),
        )?;
    }
    Ok(login_delay(
        failures.call1((name,))?.extract()?,
        limits.0,
        limits.1,
    ))
}

#[pyfunction]
pub(super) fn session_logout<'py>(
    request: &Obj<'py>,
    cookie: &Obj<'py>,
    clear: &Obj<'py>,
    hooks: Four<'py>,
    responses: Pair<'py>,
) -> PyResult<Obj<'py>> {
    let (digest, end, record, ip) = hooks;
    let py = request.py();
    let value = request.getattr("cookies")?.call_method1("get", (cookie,))?;
    if value.is_truthy()? {
        let key = digest.call1((value,))?;
        let uid = end.call1((&key,))?;
        if !uid.is_none() {
            record.call(
                (uid, "logout"),
                Some(&obj!(py,"digest"=>key,"ip"=>ip.call1((request,))?)),
            )?;
        }
    }
    let response = responses
        .0
        .call(("/login",), Some(&obj!(py,"status_code"=>303)))?;
    response.call_method(
        "delete_cookie",
        (cookie,),
        Some(&obj!(py,"path"=>"/","secure"=>true,"httponly"=>true,"samesite"=>"lax")),
    )?;
    responses.1.call1((&response,))?;
    response
        .getattr("headers")?
        .set_item("Clear-Site-Data", clear)?;
    Ok(response)
}

#[pyfunction]
pub(super) fn authenticator_state<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    decrypt: &Obj<'py>,
    decode: &Obj<'py>,
    invalid: &Obj<'py>,
) -> PyResult<(&'static str, Option<Obj<'py>>)> {
    let row = authenticator_record(db, uid)?;
    if row.is_none() || row.get_item(0)?.is_none() {
        return Ok(("off", None));
    }
    let secret = decrypt
        .call1((row.get_item(0)?,))
        .and_then(|encoded| decode.call1((encoded,)));
    match secret {
        Err(err)
            if err.matches(db.py(), invalid)? || err.is_instance_of::<PyValueError>(db.py()) =>
        {
            Ok(("reenter", None))
        }
        Err(err) => Err(err),
        Ok(value) if value.is_truthy()? => Ok(("on", Some(value))),
        Ok(_) => Ok(("reenter", None)),
    }
}

#[pyfunction]
pub(super) fn authenticator_notice<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    duration: i64,
    message: &Obj<'py>,
    hooks: Four<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let (throttle, error, push, mail) = hooks;
    if let Err(err) = throttle.call1(("totp-notice", uid.str()?, 1, duration)) {
        if err.matches(db.py(), error)? {
            return Ok(None);
        }
        return Err(err);
    }
    let opts = obj!(db.py(),"title"=>push.getattr("STUDIO")?);
    push.call_method(
        "notify_later",
        (uid, message, "settings/security", "totp-fail"),
        Some(&opts),
    )?;
    let email = mail_recipient(db, uid)?.get_item("email")?;
    let send = email.is_truthy()?
        && mail
            .call_method1("configured", (mail.call_method0("settings")?,))?
            .is_truthy()?;
    Ok(send.then_some(email))
}

#[pyfunction]
pub(super) fn authenticator_issue_challenge<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    request: &Obj<'py>,
    target: &Obj<'py>,
    accounts: &Obj<'py>,
    ip: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    accounts.call_method1("throttle", ("code-user", uid.str()?, 5, 900))?;
    accounts.call_method1("throttle", ("code-ip", ip.call1((request,))?, 20, 900))?;
    let mut email = mail_recipient(db, uid)?.get_item("email")?;
    if !email.is_truthy()? {
        email = PyString::new(db.py(), "").into_any();
    }
    accounts.call_method(
        "new_token",
        (uid, "totp", email, accounts.getattr("CODE_SEC")?),
        Some(&obj!(db.py(),"next_"=>target)),
    )
}

#[pyfunction]
pub(super) fn authenticator_verify_challenge<'py>(
    token: &Obj<'py>,
    code: &Obj<'py>,
    ip: &Obj<'py>,
    accounts: &Obj<'py>,
    verify: &Obj<'py>,
) -> PyResult<(Option<Obj<'py>>, Option<i64>)> {
    let row = accounts.call_method1("token_row", (token, "totp"))?;
    let left = accounts.call_method1("reserve_code_attempt", (row.get_item("digest")?,))?;
    if !verify
        .call1((row.get_item("user_id")?, code, "login", ip))?
        .is_truthy()?
    {
        return Ok((None, Some(left.extract()?)));
    }
    accounts.call_method1("delete_token", (token,))?;
    Ok((Some(row), None))
}

#[pyfunction]
pub(super) fn authenticator_passkey<'py>(
    request: &Obj<'py>,
    data: &Obj<'py>,
    token: &Obj<'py>,
    row: &Obj<'py>,
    accounts: &Obj<'py>,
    verify: &Obj<'py>,
) -> PyResult<bool> {
    let py = request.py();
    let credential = match json_decode(&data.call_method1("get", ("credential", ""))?) {
        Err(err)
            if err.is_instance_of::<PyValueError>(py)
                || err.is_instance_of::<PyRecursionError>(py) =>
        {
            return Ok(false);
        }
        Err(err) => return Err(err),
        Ok(value) if value.is_instance_of::<PyDict>() => value,
        Ok(_) => return Ok(false),
    };
    let key = row.get_item("digest")?;
    accounts.call_method1("reserve_code_attempt", (&key,))?;
    verify.call1((request, row.get_item("user_id")?, key, credential))?;
    accounts.call_method1("delete_token", (token,))?;
    Ok(true)
}

#[pyfunction]
pub(super) fn authenticator_setup<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    digest: &Obj<'py>,
    size: usize,
    hooks: Setup<'py>,
) -> PyResult<Obj<'py>> {
    let py = db.py();
    let (random, encode, encrypt, now, uri) = hooks;
    let secret = encode
        .call1((random.call1((size,))?,))?
        .call_method1("decode", ("ascii",))?;
    let fields = PyList::empty(py);
    fields.append("totp-setup")?;
    fields.append(digest)?;
    fields.append(&secret)?;
    fields.append(now.call0()?)?;
    let ticket = encrypt
        .call1((default_json(&fields)?,))?
        .call_method1("decode", ("ascii",))?;
    let login = authenticator_login(db, uid)?;
    let address = uri.call1((&secret, login))?;
    let result = obj!(py,"secret"=>secret,"uri"=>address,"ticket"=>ticket);
    default_json(&result)
}

#[pyfunction]
pub(super) fn passkey_verify_registration<'py>(
    credential: &Obj<'py>,
    challenge: &Obj<'py>,
    rp: &Obj<'py>,
    origin: &Obj<'py>,
    verify: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    if challenge.is_none() {
        return Err(PyValueError::new_err("нет вызова"));
    }
    let options = obj!(rp.py(),"credential"=>credential,"expected_challenge"=>challenge,"expected_rp_id"=>rp,"expected_origin"=>origin,"require_user_verification"=>true);
    verify.call((), Some(&options))
}

#[pyfunction]
pub(super) fn passkey_save_registration<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    verified: &Obj<'py>,
    body: &Obj<'py>,
    transports: &Obj<'py>,
    rp: &Obj<'py>,
    hooks: Triple<'py>,
) -> PyResult<Dict<'py>> {
    let (encode, now, handle) = hooks;
    let key = encode.call1((verified.getattr("credential_id")?,))?;
    let created = now.call0()?;
    passkey_register(
        db,
        uid,
        &key,
        verified,
        body,
        transports,
        (created.clone(), rp.clone()),
    )?;
    Ok(
        obj!(db.py(),"id"=>handle.call1((key,))?,"name"=>body.getattr("name")?,"created"=>created,"used"=>db.py().None()),
    )
}

#[pyfunction]
pub(super) fn session_unlocked(
    request: &Obj<'_>,
    method: &str,
    now: &Obj<'_>,
    unlocked: &Obj<'_>,
    forget: &Obj<'_>,
    journal: &Obj<'_>,
) -> PyResult<()> {
    unlocked.call1((request, now.call0()?))?;
    forget.call1((request,))?;
    journal.call1((request, "unlock", method))?;
    Ok(())
}

// Явно различаем открытый маршрут, отказ с готовым ответом и вызов в контексте сессии.
enum Route {
    Open,
    Denied(Value),
    Session {
        digest: Value,
        renewed: bool,
        locked: Option<Value>,
    },
}

fn admit(request: &Obj<'_>) -> PyResult<Route> {
    let py = request.py();
    let auth = py.import("auth")?;
    let path = request.getattr("url")?.getattr("path")?;
    if !session_requires_guard(path.extract()?, &auth.getattr("OPEN_API")?)? {
        return Ok(Route::Open);
    }
    let cookie = auth.getattr("COOKIE")?;
    let sid = request
        .getattr("cookies")?
        .call_method1("get", (&cookie,))?;
    let live = auth.call_method1("_live", (sid,))?;
    let mail = py.import("email_accounts")?;
    let (status, response, _, digest, renewed) = session_admit(
        request,
        live.extract()?,
        (
            cookie,
            auth.getattr("CSRF_HEADER")?,
            mail.getattr("EMAIL_PATHS")?,
            auth.getattr("SCREEN_LOCK_PATHS")?,
        ),
        (
            auth.getattr("hmac")?.getattr("compare_digest")?,
            auth.getattr("security")?.getattr("digest")?,
            mail.getattr("has_email")?,
            auth.getattr("lock_policy")?.getattr("blocks")?,
        ),
        &auth.getattr("JSONResponse")?,
    )?;
    match (status, response, digest) {
        (200, None, Some(digest)) => Ok(Route::Session {
            digest: digest.unbind(),
            renewed,
            locked: None,
        }),
        (423, Some(reply), Some(digest)) => Ok(Route::Session {
            digest: digest.unbind(),
            renewed,
            locked: Some(reply.unbind()),
        }),
        (_, Some(reply), _) => Ok(Route::Denied(reply.unbind())),
        _ => Err(pyo3::exceptions::PyRuntimeError::new_err(
            "invalid session gate result",
        )),
    }
}

#[pyfunction]
fn session_guard(request: Value, call_next: Value) -> Task {
    Task::new(move |io| async move {
        let route = Python::attach(|py| admit(request.bind(py)))?;
        let (digest, renewed, locked) = match route {
            Route::Open => return io.wait(|py| call_next.bind(py).call1((request,))).await,
            Route::Denied(reply) => return Ok(reply),
            Route::Session {
                digest,
                renewed,
                locked,
            } => (digest, renewed, locked),
        };
        let response = match locked {
            Some(reply) => reply,
            None => {
                io.wait(|py| {
                    py.import("auth")?
                        .call_method1("_in_session", (&request, call_next))
                })
                .await?
            }
        };
        Python::attach(|py| {
            if renewed {
                let auth = py.import("auth")?;
                let sid = request
                    .bind(py)
                    .getattr("cookies")?
                    .get_item(auth.getattr("COOKIE")?)?;
                auth.call_method1("_set_cookie", (&response, sid))?;
            }
            session_cache(
                &response.bind(py).getattr("headers")?,
                &py.import("lock_policy")?
                    .call_method1("session", (digest,))?,
            )?;
            Ok(response)
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(session_guard, m)?)?;
    m.add_class::<PasswordConfirmation>()?;
    m.add_function(wrap_pyfunction!(session_rehash, m)?)?;
    m.add_function(wrap_pyfunction!(session_checked_login, m)?)?;
    m.add_function(wrap_pyfunction!(session_admin, m)?)?;
    m.add_function(wrap_pyfunction!(session_admit, m)?)?;
    m.add_function(wrap_pyfunction!(session_password_start, m)?)?;
    m.add_function(wrap_pyfunction!(session_password_finish, m)?)?;
    m.add_function(wrap_pyfunction!(session_login_response, m)?)?;
    m.add_function(wrap_pyfunction!(session_login_failure, m)?)?;
    m.add_function(wrap_pyfunction!(session_logout, m)?)?;
    m.add_function(wrap_pyfunction!(authenticator_state, m)?)?;
    m.add_function(wrap_pyfunction!(authenticator_notice, m)?)?;
    m.add_function(wrap_pyfunction!(authenticator_issue_challenge, m)?)?;
    m.add_function(wrap_pyfunction!(authenticator_verify_challenge, m)?)?;
    m.add_function(wrap_pyfunction!(authenticator_passkey, m)?)?;
    m.add_function(wrap_pyfunction!(authenticator_setup, m)?)?;
    m.add_function(wrap_pyfunction!(passkey_verify_registration, m)?)?;
    m.add_function(wrap_pyfunction!(passkey_save_registration, m)?)?;
    m.add_function(wrap_pyfunction!(session_unlocked, m)?)?;
    Ok(())
}
