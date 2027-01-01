//! OIDC для Cleaner. Проверка продолжения входа, выпуск кода и обмен билетов.
use crate::{
    agent_json::json_bytes,
    cleaner_login::cleaner_authorize,
    directory_identity::{oidc_basic, oidc_continuation, oidc_pending},
    login_forms::{oidc_form, oidc_ticket_body},
    oidc_fields::{oidc_bearer, oidc_profile, oidc_request},
    oidc_store::{oidc_grant_owner, oidc_store_code, oidc_token_subject},
    owner_lists::cleaner_renew_workspace,
    sqlite::Obj,
    url_fields::url64,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PyString};
use sha2::{Digest, Sha256};

type Dict<'py> = Bound<'py, PyDict>;
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type GrantHooks<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type ResultPair<'py> = (Option<&'static str>, Option<Obj<'py>>);
type Request<'py> = (Option<String>, Option<&'static str>, Option<Obj<'py>>, bool);

#[path = "cleaner_oidc.rs"]
mod responses;

#[derive(PartialEq, Eq, Hash)]
#[pyclass(module = "studio_native._core", frozen, get_all, eq, hash)]
struct CleanerFlow {
    state: String,
    nonce: String,
    challenge: String,
}

#[pymethods]
impl CleanerFlow {
    #[new]
    fn new(state: String, nonce: String, challenge: String) -> Self {
        Self {
            state,
            nonce,
            challenge,
        }
    }
}

#[pyfunction]
fn cleaner_signing_input<'py>(
    cfg: &Obj<'py>,
    source: &Obj<'py>,
    nonce: &Obj<'py>,
    access: &Obj<'py>,
    now: i64,
    options: (String, String, i64),
) -> PyResult<String> {
    let py = cfg.py();
    let (key, client, lifetime) = options;
    let header = obj!(py,"alg"=>"RS256","kid"=>key,"typ"=>"JWT");
    let bytes = access.call_method1("encode", ("ascii",))?;
    let hash = Sha256::digest(bytes.cast::<PyBytes>()?.as_bytes());
    let payload = obj!(py,"iss"=>cfg.getattr("issuer")?,"aud"=>client,"sub"=>source.get_item("subject")?,"nonce"=>nonce,
                     "iat"=>now,"exp"=>now+lifetime,"preferred_username"=>source.get_item("login")?,"at_hash"=>url64(&hash[..16]));
    let encode = |data: &Dict<'_>| -> PyResult<String> {
        Ok(url64(json_bytes(data, true, true, None, true)?.as_bytes()))
    };
    Ok(format!("{}.{}", encode(&header)?, encode(&payload)?))
}

#[pyfunction]
fn cleaner_jwks<'py>(numbers: &Obj<'py>, kid: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = numbers.py();
    let number = |field: &str| -> PyResult<String> {
        let value = numbers.getattr(field)?;
        let size = value
            .call_method0("bit_length")?
            .extract::<usize>()?
            .div_ceil(8);
        Ok(url64(
            value
                .call_method1("to_bytes", (size, "big"))?
                .cast::<PyBytes>()?
                .as_bytes(),
        ))
    };
    let key = obj!(py,"kty"=>"RSA","use"=>"sig","alg"=>"RS256","kid"=>kid,"n"=>number("n")?,"e"=>number("e")?);
    Ok(obj!(py,"keys"=>PyList::new(py,[key])?))
}

#[pyfunction]
pub(super) fn cleaner_pending_flow<'py>(
    cfg: &Obj<'py>,
    token: &Obj<'py>,
    lifetime: i64,
    now: &Obj<'py>,
    key: &Obj<'py>,
    hooks: (Obj<'py>, Obj<'py>),
) -> PyResult<Option<Obj<'py>>> {
    if cfg.is_none() || !token.is_truthy()? || token.len()? > 2048 {
        return Ok(None);
    }
    let cipher = hooks.0.call1((key,))?;
    let data = token.call_method1("encode", ("ascii",))?;
    let opts = obj!(cfg.py(),"ttl"=>lifetime,"current_time"=>now.call0()?.extract::<f64>()? as i64);
    let plain = cipher.call_method("decrypt_at_time", (data,), Some(&opts))?;
    oidc_pending(cfg, &plain, &hooks.1)
}

#[pyfunction]
pub(super) fn cleaner_continuation_cookie<'py>(
    cfg: &Obj<'py>,
    flow: &Obj<'py>,
    cipher: &Obj<'py>,
    now: &Obj<'py>,
    name: &Obj<'py>,
    age: i64,
) -> PyResult<Dict<'py>> {
    let payload = oidc_continuation(cfg, flow)?;
    let value = cipher
        .call_method1(
            "encrypt_at_time",
            (payload, now.call0()?.extract::<f64>()? as i64),
        )?
        .call_method1("decode", ("ascii",))?;
    Ok(
        obj!(cfg.py(),"key"=>name,"value"=>value,"max_age"=>age,"path"=>"/","secure"=>true,"httponly"=>true,"samesite"=>"lax"),
    )
}

#[pyfunction]
fn cleaner_login_action<'py>(
    db: &Obj<'py>,
    cfg: &Obj<'py>,
    flow: &Obj<'py>,
    cookie: &Obj<'py>,
    options: (bool, bool, f64),
    checks: Four<'py>,
    issue: Four<'py>,
) -> PyResult<ResultPair<'py>> {
    let (resumed, silent, lifetime) = options;
    let (session, action) = cleaner_authorize(
        cookie, resumed, silent, &checks.0, &checks.1, &checks.2, &checks.3,
    )?;
    let Some(session) = session else {
        return Ok((action, None));
    };
    let (now, new, digest, binding) = issue;
    let moment = now.call0()?.extract::<f64>()?;
    let code = new.call0()?;
    oidc_store_code(
        db,
        &digest.call1((&code,))?,
        &session,
        &binding.call1((cfg,))?,
        flow,
        moment,
        lifetime,
    )?;
    Ok((None, Some(code)))
}

#[pyfunction]
pub(super) fn cleaner_login_response<'py>(
    db: &Obj<'py>,
    cfg: &Obj<'py>,
    flow: &Obj<'py>,
    cookie: &Obj<'py>,
    options: (bool, bool, f64),
    checks: Four<'py>,
    hooks: (Four<'py>, Four<'py>),
) -> PyResult<Obj<'py>> {
    let (issue, (continue_at, finish, redirect, headers)) = hooks;
    let (action, code) = cleaner_login_action(db, cfg, flow, cookie, options, checks, issue)?;
    let resumed = options.0;
    let py = db.py();
    match action {
        Some("login") => continue_at.call1((cfg, flow, "/login?continue=cleaner")),
        Some("unlock") => {
            let target = "/#/cleaner?continue=cleaner";
            if resumed {
                redirect.call(
                    (target,),
                    Some(&obj!(py, "status_code" => 303, "headers" => headers)),
                )
            } else {
                continue_at.call1((cfg, flow, target))
            }
        }
        _ => {
            let kwargs = obj!(py, "resumed" => resumed);
            if let Some(reason) = action {
                kwargs.set_item("error", reason)?;
            } else {
                kwargs.set_item("code", code)?;
            }
            finish.call((cfg, flow.getattr("state")?), Some(&kwargs))
        }
    }
}

#[pyfunction]
fn cleaner_login_request<'py>(
    request: &Obj<'py>,
    cfg: &Obj<'py>,
    client: &str,
    flow: &Obj<'py>,
) -> PyResult<Request<'py>> {
    if request.getattr("scope")?.get_item("query_string")?.len()? > 2048 {
        return Ok((None, Some("invalid_request"), None, false));
    }
    let params = request.getattr("query_params")?;
    let (state, issue) = oidc_request(
        params.call_method0("multi_items")?.extract()?,
        client,
        cfg.getattr("redirect_uri")?.extract()?,
    );
    if state.is_none() || issue.is_some() {
        return Ok((state, issue, None, false));
    }
    let flow = flow.call1((
        &state,
        params.get_item("nonce")?,
        params.get_item("code_challenge")?,
    ))?;
    Ok((
        state,
        None,
        Some(flow),
        params.call_method1("get", ("prompt",))?.eq("none")?,
    ))
}

#[pyfunction]
fn cleaner_client_auth(
    headers: &Obj<'_>,
    client: &str,
    secret: &str,
    compare: &Obj<'_>,
) -> PyResult<bool> {
    let values = headers.call_method1("getlist", ("authorization",))?;
    let Some(credentials) = oidc_basic(values.cast()?)? else {
        return Ok(false);
    };
    let expected = PyString::new(headers.py(), &format!("{client}:{secret}"))
        .call_method1("encode", ("ascii",))?;
    compare.call1((credentials, expected))?.is_truthy()
}

#[pyfunction]
fn cleaner_accepts_body(headers: &Obj<'_>, expected: &str) -> PyResult<bool> {
    let value = headers.call_method1("get", ("content-type", ""))?;
    let raw = value.extract::<&str>()?;
    Ok(crate::text::trim(raw.split(';').next().unwrap_or_default()).eq_ignore_ascii_case(expected))
}

/// Reject credentials and media type before the ASGI adapter reads the request body.
#[pyfunction]
pub(super) fn cleaner_token_guard<'py>(
    cfg: &Obj<'py>,
    headers: &Obj<'py>,
    client: &str,
    form: bool,
    compare: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    if cfg.is_none() {
        return error.call1(("not_configured", 404)).map(Some);
    }
    if !cleaner_client_auth(headers, client, cfg.getattr("secret")?.extract()?, compare)? {
        let challenge = if form {
            Some(obj!(cfg.py(), "WWW-Authenticate" => "Basic realm=\"Cleaner\""))
        } else {
            None
        };
        return error
            .call(("invalid_client", 401), challenge.as_ref())
            .map(Some);
    }
    let expected = if form {
        "application/x-www-form-urlencoded"
    } else {
        "application/json"
    };
    if !cleaner_accepts_body(headers, expected)? {
        return error.call1(("invalid_request",)).map(Some);
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn cleaner_token_result<'py>(
    body: Option<&[u8]>,
    cfg: &Obj<'py>,
    client: &str,
    exchange: &Obj<'py>,
) -> PyResult<ResultPair<'py>> {
    let Some(body) = body else {
        return Ok((Some("invalid_request"), None));
    };
    let (issue, code, verifier) = oidc_form(body, client, cfg.getattr("redirect_uri")?.extract()?);
    if issue.is_some() {
        return Ok((issue, None));
    }
    let result = exchange.call1((cfg, code, verifier))?;
    if result.is_truthy()? {
        Ok((None, Some(result)))
    } else {
        Ok((Some("invalid_grant"), None))
    }
}

#[pyfunction]
fn cleaner_user_subject<'py>(
    db: &Obj<'py>,
    cfg: &Obj<'py>,
    headers: &Obj<'py>,
    now: &Obj<'py>,
    hooks: Triple<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let Some(access) = oidc_bearer(
        headers
            .call_method1("getlist", ("authorization",))?
            .extract()?,
    ) else {
        return Ok(None);
    };
    let moment = now.call0()?.extract()?;
    let (digest, binding, locked) = hooks;
    oidc_token_subject(
        db,
        &digest.call1((access,))?,
        binding.call1((cfg,))?.extract()?,
        moment,
        &locked,
    )
}

#[pyfunction]
pub(super) fn cleaner_redeem_ticket<'py>(
    db: &Obj<'py>,
    cfg: &Obj<'py>,
    body: &Obj<'py>,
    prefix: &str,
    workspace: bool,
    lifetime: f64,
    hooks: GrantHooks<'py>,
) -> PyResult<ResultPair<'py>> {
    let py = db.py();
    let (now, binding, digest, locked, mac) = hooks;
    let token = match oidc_ticket_body(body, prefix) {
        Err(err) if err.is_instance_of::<PyValueError>(py) => {
            return Ok((Some("invalid_request"), None));
        }
        Err(err) => return Err(err),
        Ok(None) => return Ok((Some("invalid_token"), None)),
        Ok(Some(token)) => token,
    };
    let moment = now.call0()?.extract::<f64>()?;
    let client = binding.call1((cfg,))?.extract::<String>()?;
    let scope = if workspace {
        "workspace-grant:"
    } else {
        "manual:"
    };
    let grant = PyString::new(py, &format!("{scope}{client}"));
    let owner = oidc_grant_owner(
        db,
        &digest.call1((token,))?,
        &grant,
        moment,
        workspace,
        &locked,
    )?;
    let Some((session, source)) = owner else {
        return Ok((Some("invalid_token"), None));
    };
    let access = if workspace {
        let material = PyString::new(py, &format!("cleaner-workspace\0{client}\0{session}"))
            .call_method1("encode", ("ascii",))?;
        let key = cfg.getattr("secret")?.call_method1("encode", ("ascii",))?;
        let value = mac.call1((key, material, "sha256"))?;
        let access = url64(value.cast::<PyBytes>()?.as_bytes());
        cleaner_renew_workspace(
            db,
            &digest.call1((&access,))?,
            &session,
            &client,
            &source,
            moment,
            lifetime,
        )?;
        Some(access)
    } else {
        None
    };
    Ok((
        None,
        Some(oidc_profile(&source, access.as_deref())?.into_any()),
    ))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    responses::register(m)?;
    m.add_class::<CleanerFlow>()?;
    m.add_function(wrap_pyfunction!(cleaner_login_response, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_token_guard, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_signing_input, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_jwks, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_pending_flow, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_continuation_cookie, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_login_action, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_login_request, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_client_auth, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_accepts_body, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_token_result, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_user_subject, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_redeem_ticket, m)?)?;
    Ok(())
}
