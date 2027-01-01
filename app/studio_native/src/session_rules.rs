//! Повторная проверка прав после чтения тела, блокировка и второй фактор.
use crate::{
    agent_json::json_decode,
    identity_records::{authenticator_redeem, login_mail_setting},
    login_forms::login_fields,
    mail_store::authenticator_advance,
    screen::lock_route,
    server_fields::authenticator_input,
    sqlite::Obj,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFrozenSet, PyString};

type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Login<'py> = (String, String, String, bool, Obj<'py>);
type Credentials<'py> = (Obj<'py>, String, String, bool);

#[pyfunction]
pub(super) fn session_requires_guard(path: &str, public: &Obj<'_>) -> PyResult<bool> {
    Ok((path == "/api" || path.starts_with("/api/")) && !public.contains(path)?)
}

#[pyfunction]
pub(super) fn session_revalidate<'py>(
    request: &Obj<'py>,
    cookie: &Obj<'py>,
    paths: &Obj<'py>,
    live: &Obj<'py>,
    policy: &Obj<'py>,
    admin: &Obj<'py>,
) -> PyResult<u16> {
    let py = request.py();
    let state = request.getattr("state")?;
    if !state.hasattr("digest")? {
        return Ok(200);
    }
    let digest = state.getattr("digest")?;
    if digest.is_none() {
        return Ok(200);
    }
    let method = request.getattr("scope")?.call_method1("get", ("method",))?;
    if method.eq("GET")? || method.eq("HEAD")? {
        return Ok(200);
    }
    let value = request.getattr("cookies")?.call_method1("get", (cookie,))?;
    let current = live.call((value,), Some(&obj!(py,"renew"=>false)))?;
    if current.is_none() {
        return Ok(401);
    }
    let (user, _, _, screen): Four = current.extract()?;
    if screen.is_truthy()?
        && !paths.contains(request.getattr("url")?.getattr("path")?)?
        && policy
            .call_method1("blocks", (request, user.getattr("id")?, &digest))?
            .is_truthy()?
    {
        return Ok(423);
    }
    state.setattr("user", user)?;
    state.setattr("locked", &screen)?;
    if state.hasattr("admin_required")? && state.getattr("admin_required")?.is_truthy()? {
        admin.call1((request,))?;
    }
    let hidden = if screen.is_truthy()? {
        py.get_type::<PyFrozenSet>()
            .call1((policy.call_method1("hidden", (digest,))?,))?
    } else {
        PyFrozenSet::empty(py)?.into_any()
    };
    policy
        .getattr("RESTRICTED")?
        .call_method1("set", (hidden,))?;
    Ok(200)
}

#[pyfunction]
pub(super) fn session_cache(headers: &Obj<'_>, policy: &Obj<'_>) -> PyResult<()> {
    if policy.is_truthy()? && policy.get_item("screen_lock")?.is_truthy()? {
        headers.set_item("Cache-Control", "no-store")?;
    } else {
        headers.call_method1("setdefault", ("Cache-Control", "no-store"))?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn session_blocks<'py>(
    request: &Obj<'py>,
    uid: &Obj<'py>,
    digest: &Obj<'py>,
    row: &Obj<'py>,
    expired: &Obj<'py>,
    rules: Four<'py>,
    readers: Triple<'py>,
) -> PyResult<bool> {
    if !expired.call1((row,))?.is_truthy()? {
        return Ok(false);
    }
    let (sections, cross, get, post) = rules;
    let result = lock_route(
        request.getattr("url")?.getattr("path")?.extract()?,
        request.getattr("method")?.extract()?,
        &json_decode(&row.get_item("screen_lock_sections")?)?,
        &sections,
        cross.cast::<PyDict>()?,
        &get,
        &post,
    )?;
    if result.is_instance_of::<PyBool>() {
        return result.is_truthy();
    }
    let (kind, id): (Obj, Obj) = result.extract()?;
    let (scans, media, hidden) = readers;
    let reader = if kind.eq("scan")? { scans } else { media };
    let affected = reader.call1((uid, id))?;
    Ok(!affected
        .call_method1("isdisjoint", (hidden.call1((digest,))?,))?
        .is_truthy()?)
}

#[pyfunction]
pub(super) fn session_protect_change(current: &Obj<'_>, body: &Obj<'_>) -> PyResult<bool> {
    if !current.get_item("screen_lock")?.is_truthy()? {
        return Ok(false);
    }
    if !body.getattr("enabled")?.is_truthy()? {
        return Ok(true);
    }
    let fields = body.getattr("model_fields_set")?;
    Ok(fields.contains("sections")? || fields.contains("timeout")?)
}

#[pyfunction]
fn session_login_form<'py>(
    body: &[u8],
    request: &Obj<'py>,
    oidc: &Obj<'py>,
    identity: &Obj<'py>,
) -> PyResult<Login<'py>> {
    let (typed, password, mut target) = login_fields(body);
    let redirect = oidc.getattr("LOGIN_NEXT")?.eq(&target)?;
    let sso = redirect && !oidc.call_method1("pending", (request,))?.is_none();
    if redirect && !sso {
        target.clear();
    }
    let name = identity.call1((PyString::new(request.py(), &typed).call_method0("lower")?,))?;
    Ok((typed, password, target, sso, name))
}

#[pyfunction]
fn session_factor<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    enabled: &Obj<'py>,
) -> PyResult<&'static str> {
    let row = login_mail_setting(db, uid)?;
    Ok(if enabled.call1((uid,))?.is_truthy()? {
        "totp"
    } else if row.get_item("email_codes")?.is_truthy()? {
        "code"
    } else {
        ""
    })
}

#[pyfunction]
pub(super) fn session_factor_response<'py>(
    path: &str,
    token: &Obj<'py>,
    redirect: &Obj<'py>,
    set_cookie: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let response = redirect.call((path,), Some(&obj!(token.py(),"status_code"=>303)))?;
    set_cookie.call1((&response, token))?;
    response
        .getattr("headers")?
        .set_item("Cache-Control", "no-store")?;
    Ok(response)
}

/// Передаём пароль непосредственно проверке. Для повторного показа формы
/// оставляем только исходное написание имени, адрес после входа и режим OIDC.
#[pyfunction]
pub(super) fn session_password_step<'py>(
    request: &Obj<'py>,
    ip: &Obj<'py>,
    foreign: bool,
    body: Option<&[u8]>,
) -> PyResult<(Option<Obj<'py>>, Option<Credentials<'py>>)> {
    let py = request.py();
    let app = py.import("auth")?;
    let log = app.getattr("log")?;
    if foreign {
        log.call_method1("warning", ("вход с %s: чужой Origin", ip))?;
        let response = app.call_method1("_login_page", ("Запрос пришёл с чужого сайта", 403))?;
        return Ok((Some(response), None));
    }
    let Some(body) = body else {
        log.call_method1(
            "warning",
            (
                "вход с %s: тело длиннее %d байт",
                ip,
                app.getattr("LOGIN_BODY_MAX")?,
            ),
        )?;
        return Ok((
            Some(app.call_method1("_login_page", ("Слишком длинный запрос", 413))?),
            None,
        ));
    };
    let (typed, password, target, sso, name) = session_login_form(
        body,
        request,
        py.import("cleaner_oidc")?.as_any(),
        &app.getattr("identity_name")?,
    )?;
    if app.call_method1("locked", (&name, ip))?.is_truthy()? {
        log.call_method1("warning", ("вход с %s: пауза", ip))?;
        let page = app.call_method(
            "_login_page",
            ("Слишком много попыток — подождите 15 минут", 429, typed),
            Some(&obj!(py, "sso"=>sso)),
        )?;
        return Ok((Some(page), None));
    }
    let verify = app.call_method1("check_password", (name, password, ip))?;
    Ok((None, Some((verify, typed, target, sso))))
}

/// Вход без второго фактора и вызов TOTP не уступают цикл после проверки пароля.
#[pyfunction]
pub(super) fn session_second_step<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    request: &Obj<'py>,
    ip: &Obj<'py>,
    form: (&str, &str, bool),
) -> PyResult<(Option<Obj<'py>>, Option<Obj<'py>>)> {
    let py = db.py();
    let app = py.import("auth")?;
    let (typed, target, sso) = form;
    if uid.is_none() {
        app.getattr("log")?
            .call_method1("warning", ("вход с %s: неверно", ip))?;
        let page = app.call_method(
            "_login_page",
            ("Неверный логин или пароль", 401, typed),
            Some(&obj!(py, "sso"=>sso)),
        )?;
        return Ok((Some(page), None));
    }
    let totp = py.import("totp")?;
    let mail = py.import("email_accounts")?;
    match session_factor(db, uid, &totp.getattr("enabled")?)? {
        "totp" => {
            let token = totp.call_method1("challenge", (uid, request, target))?;
            let response = session_factor_response(
                "/account/totp",
                &token,
                &app.getattr("RedirectResponse")?,
                &mail.getattr("challenge_cookie")?,
            )?;
            Ok((Some(response), None))
        }
        "code" => Ok((
            None,
            Some(mail.call_method1("login_code", (uid, request, target))?),
        )),
        _ => Ok((None, None)),
    }
}

#[pyfunction]
pub(super) fn authenticator_match(
    secret: &Obj<'_>,
    code: &Obj<'_>,
    now: f64,
    after: i64,
    timing: (f64, i64),
    generate: &Obj<'_>,
    compare: &Obj<'_>,
) -> PyResult<Option<i64>> {
    let (duration, window) = timing;
    let current = (now / duration).floor() as i64;
    for step in current.saturating_sub(window)..=current.saturating_add(window) {
        if step > after
            && compare
                .call1((generate.call1((secret, step))?, code))?
                .is_truthy()?
        {
            return Ok(Some(step));
        }
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn authenticator_accept<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    code: &str,
    rules: (usize, String),
    hooks: Four<'py>,
) -> PyResult<(bool, bool)> {
    let (read, now, matching, digest) = hooks;
    let (code, numeric) = authenticator_input(code, rules.0, &rules.1);
    let secret = read.call1((uid,))?;
    if secret.is_none() {
        return Ok((false, false));
    }
    if numeric {
        let text = PyString::new(db.py(), &code);
        let accepted = authenticator_advance(db, uid.extract()?, &secret, &text, &now, &matching)?;
        return Ok((accepted, false));
    }
    let used = !code.is_empty()
        && authenticator_redeem(db, uid, &digest.call1((uid, code))?)?.is_truthy()?;
    Ok((used, used))
}

#[pyfunction]
pub(super) fn authenticator_attempt<'py>(
    uid: i64,
    code: &Obj<'py>,
    source: &Obj<'py>,
    ip: &Obj<'py>,
    limits: (i64, i64),
    throttle: &Obj<'py>,
    hooks: Triple<'py>,
) -> PyResult<bool> {
    let (accept, record, notice) = hooks;
    let key = uid.to_string();
    throttle.call_method1("throttle", ("totp-user", &key, limits.0, limits.1))?;
    if accept.call1((uid, code, ip))?.is_truthy()? {
        throttle.call_method1("refund", ("totp-user", key))?;
        return Ok(true);
    }
    record.call(
        (uid, "totp_fail"),
        Some(&obj!(ip.py(),"detail"=>source,"ip"=>ip)),
    )?;
    notice.call1((uid,))?;
    Ok(false)
}

#[pyfunction]
pub(super) fn authenticator_ticket<'py>(
    ticket: &Obj<'py>,
    expected: &Obj<'py>,
    lifetime: f64,
    now: &Obj<'py>,
    decrypt: &Obj<'py>,
    decode: &Obj<'py>,
) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let data = json_decode(&decrypt.call1((ticket.call_method1("encode", ("ascii",))?,))?)?;
    if data.len()? != 4 || data.get_item(0)?.ne("totp-setup")? || data.get_item(1)?.ne(expected)? {
        return Err(PyValueError::new_err(()));
    }
    let age = now.call0()?.extract::<f64>()? - data.get_item(3)?.extract::<f64>()?;
    if !(0.0..lifetime).contains(&age) {
        return Err(PyValueError::new_err(()));
    }
    let secret = data.get_item(2)?;
    let decoded = decode.call1((&secret,))?;
    Ok((secret, decoded))
}

#[pyfunction]
pub(super) fn authenticator_recovery_codes(
    alphabet: &Obj<'_>,
    count: usize,
    choose: &Obj<'_>,
) -> PyResult<Vec<String>> {
    let mut codes = Vec::new();
    for _ in 0..count {
        let mut code = String::with_capacity(10);
        for _ in 0..10 {
            code.push(choose.call1((alphabet,))?.extract::<char>()?);
        }
        codes.push(code);
    }
    Ok(codes)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(session_password_step, m)?)?;
    m.add_function(wrap_pyfunction!(session_second_step, m)?)?;
    m.add_function(wrap_pyfunction!(session_requires_guard, m)?)?;
    m.add_function(wrap_pyfunction!(session_revalidate, m)?)?;
    m.add_function(wrap_pyfunction!(session_cache, m)?)?;
    m.add_function(wrap_pyfunction!(session_blocks, m)?)?;
    m.add_function(wrap_pyfunction!(session_protect_change, m)?)?;
    m.add_function(wrap_pyfunction!(session_login_form, m)?)?;
    m.add_function(wrap_pyfunction!(session_factor, m)?)?;
    m.add_function(wrap_pyfunction!(session_factor_response, m)?)?;
    m.add_function(wrap_pyfunction!(authenticator_match, m)?)?;
    m.add_function(wrap_pyfunction!(authenticator_accept, m)?)?;
    m.add_function(wrap_pyfunction!(authenticator_attempt, m)?)?;
    m.add_function(wrap_pyfunction!(authenticator_ticket, m)?)?;
    m.add_function(wrap_pyfunction!(authenticator_recovery_codes, m)?)?;
    Ok(())
}
