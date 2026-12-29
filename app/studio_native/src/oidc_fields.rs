//! Синтаксис запросов Cleaner. Неоднозначные параметры запрещены, включая повторы одинаковых значений.
use crate::schema::{at, string};
use pyo3::prelude::*;
use pyo3::types::PyDict;
use std::collections::HashMap;

#[pyfunction]
fn oidc_metadata<'py>(py: Python<'py>, issuer: &str) -> PyResult<Bound<'py, PyDict>> {
    Ok(obj!(py,
        "issuer"=>issuer,
        "authorization_endpoint"=>format!("{issuer}/oidc/authorize"),
        "token_endpoint"=>format!("{issuer}/oidc/token"),
        "userinfo_endpoint"=>format!("{issuer}/oidc/userinfo"),
        "jwks_uri"=>format!("{issuer}/oidc/jwks"),
        "response_types_supported"=>vec!["code"],
        "response_modes_supported"=>vec!["query"],
        "grant_types_supported"=>vec!["authorization_code"],
        "subject_types_supported"=>vec!["public"],
        "scopes_supported"=>vec!["openid"],
        "id_token_signing_alg_values_supported"=>vec!["RS256"],
        "token_endpoint_auth_methods_supported"=>vec!["client_secret_basic"],
        "code_challenge_methods_supported"=>vec!["S256"],
        "claims_supported"=>vec!["iss","aud","sub","nonce","iat","exp","preferred_username","at_hash"]))
}

type Params = HashMap<String, Vec<String>>;

fn single<'a>(params: &'a Params, name: &str) -> Option<&'a str> {
    match params.get(name)?.as_slice() {
        [value] => Some(value),
        _ => None,
    }
}

fn base_char(b: u8) -> bool {
    b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-')
}
fn opaque(s: &str) -> bool {
    (16..=128).contains(&s.len()) && s.bytes().all(base_char)
}
fn token(s: &str) -> bool {
    s.len() == 43 && s.bytes().all(base_char)
}
fn verifier(s: &str) -> bool {
    (43..=128).contains(&s.len()) && s.bytes().all(|b| base_char(b) || matches!(b, b'.' | b'~'))
}

#[pyfunction]
pub(super) fn oidc_request(
    pairs: Vec<(String, String)>,
    client: &str,
    redirect: &str,
) -> (Option<String>, Option<&'static str>) {
    let mut params = Params::new();
    for (key, value) in pairs {
        params.entry(key).or_default().push(value);
    }
    let get = |key: &str| single(&params, key);
    let allowed = |key: &str, value: &str| !params.contains_key(key) || get(key) == Some(value);
    let state = get("state").filter(|v| opaque(v));
    if get("client_id") != Some(client) || get("redirect_uri") != Some(redirect) || state.is_none()
    {
        return (None, Some("invalid_request"));
    }
    let error = if get("response_type") != Some("code") || !allowed("response_mode", "query") {
        Some("unsupported_response_type")
    } else if get("scope") != Some("openid") {
        Some("invalid_scope")
    } else if get("code_challenge_method") != Some("S256")
        || !get("nonce").is_some_and(opaque)
        || !get("code_challenge").is_some_and(token)
        || !allowed("prompt", "none")
    {
        Some("invalid_request")
    } else {
        None
    };
    (state.map(str::to_owned), error)
}

#[pyfunction]
fn oidc_grant(form: Params, client: &str, redirect: &str) -> Option<&'static str> {
    grant_issue(&form, client, redirect)
}

pub(super) fn grant_issue(form: &Params, client: &str, redirect: &str) -> Option<&'static str> {
    let get = |key: &str| single(form, key);
    if get("grant_type") != Some("authorization_code") {
        return Some("unsupported_grant_type");
    }
    if get("redirect_uri") != Some(redirect)
        || form.contains_key("client_secret")
        || (form.contains_key("client_id") && get("client_id") != Some(client))
    {
        return Some("invalid_grant");
    }
    let (Some(code), Some(proof)) = (get("code"), get("code_verifier")) else {
        return Some("invalid_request");
    };
    (!token(code) || !verifier(proof)).then_some("invalid_grant")
}

#[pyfunction]
pub(super) fn oidc_bearer(headers: Vec<String>) -> Option<String> {
    let [header] = headers.as_slice() else {
        return None;
    };
    let (scheme, value) = header.split_once(' ')?;
    (scheme.eq_ignore_ascii_case("bearer") && token(value)).then(|| value.to_owned())
}

#[pyfunction]
pub(super) fn oidc_ticket(payload: &Bound<'_, PyAny>, prefix: &str) -> Option<String> {
    at(payload, &["token"])
        .and_then(string)
        .filter(|s| s.strip_prefix(prefix).is_some_and(token))
}

#[pyfunction]
pub(super) fn oidc_profile<'py>(
    source: &Bound<'py, PyAny>,
    access: Option<&str>,
) -> PyResult<Bound<'py, PyDict>> {
    let result = obj!(source.py(),"sub"=>source.get_item("subject")?,"preferred_username"=>source.get_item("login")?);
    if let Some(value) = access {
        result.set_item("access_token", value)?;
    }
    Ok(result)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(oidc_metadata, m)?)?;
    m.add_function(wrap_pyfunction!(oidc_request, m)?)?;
    m.add_function(wrap_pyfunction!(oidc_grant, m)?)?;
    m.add_function(wrap_pyfunction!(oidc_bearer, m)?)?;
    m.add_function(wrap_pyfunction!(oidc_ticket, m)?)?;
    m.add_function(wrap_pyfunction!(oidc_profile, m)?)?;
    Ok(())
}
