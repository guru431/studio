//! Политика шлюза, подтверждение предпросмотра, доступ ручной очистки.
use crate::{
    cleaner_data::cleaner_preview_fields,
    cleaner_records::cleaner_begin_manual,
    cleaner_store::cleaner_store_settings,
    cleaner_tickets::{cleaner_changed_settings, cleaner_identifier, cleaner_ticket_space},
    connection_rules::endpoint_problem,
    sqlite::Obj,
    text::trim,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyList, PyString};

type Dict<'py> = Bound<'py, PyDict>;
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type PreviewFields<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

#[path = "cleaner_responses.rs"]
mod responses;

#[pyclass(module = "studio_native._core", get_all, set_all)]
struct CleanerPreview {
    user_id: Option<i64>,
    item_id: String,
    conn: Py<PyAny>,
    snapshot: Py<PyAny>,
    model: String,
    messages: Py<PyAny>,
    remote_id: String,
    receipt: String,
    expires: f64,
    route: String,
    local_model: String,
}

#[pymethods]
impl CleanerPreview {
    #[new]
    #[allow(clippy::too_many_arguments)] // Preserve the Python constructor used by cleaner_prepare_preview.
    #[pyo3(signature=(user_id, item_id, conn, snapshot, model="", messages=None, remote_id="",
                     receipt="", expires=0.0, route="cloud", local_model=""))]
    fn new(
        py: Python<'_>,
        user_id: Option<i64>,
        item_id: String,
        conn: Py<PyAny>,
        snapshot: Py<PyAny>,
        model: &str,
        messages: Option<Py<PyAny>>,
        remote_id: &str,
        receipt: &str,
        expires: f64,
        route: &str,
        local_model: &str,
    ) -> Self {
        Self {
            user_id,
            item_id,
            conn,
            snapshot,
            model: model.to_owned(),
            messages: messages.unwrap_or_else(|| PyList::empty(py).into_any().unbind()),
            remote_id: remote_id.to_owned(),
            receipt: receipt.to_owned(),
            expires,
            route: route.to_owned(),
            local_model: local_model.to_owned(),
        }
    }
}

/// The service endpoint is distinct from the provider, even for a routed request.
#[pyfunction]
pub(super) fn cleaner_connection<'py>(
    factory: &Obj<'py>,
    uid: &Obj<'py>,
    base: &Obj<'py>,
    proxied: bool,
) -> PyResult<Obj<'py>> {
    let py = base.py();
    factory.call(
        (
            0,
            uid,
            "Cleaner",
            "openai",
            base,
            pyo3::types::PyFrozenSet::empty(py)?,
            proxied,
        ),
        Some(&obj!(py, "server_only" => true, "cleaner" => true)),
    )
}

#[pyfunction]
fn cleaner_address(text: &str, upstream: &Obj<'_>) -> PyResult<String> {
    let raw = trim(text).trim_end_matches('/');
    if !raw.is_empty() {
        let url = upstream.call_method1("_parse", (raw,))?;
        if let Some(issue) = endpoint_problem(raw, &url, &upstream.getattr("DEFAULT_PORTS")?, true)?
        {
            return Err(PyValueError::new_err(issue));
        }
        if !upstream.call_method1("is_allowed", (raw,))?.is_truthy()? {
            return Err(PyValueError::new_err((
                "server",
                "адрес Cleaner должен быть в списке разрешённых адресов",
            )));
        }
    }
    Ok(raw.to_owned())
}

#[pyfunction]
fn cleaner_apply_settings<'py>(
    db: &Obj<'py>,
    body: &Obj<'py>,
    previous: &Obj<'py>,
    keys: (String, String),
    hooks: Triple<'py>,
) -> PyResult<(bool, bool, bool, bool)> {
    let py = db.py();
    let (address, secret, encrypt) = hooks;
    let base = address.call1((body.getattr("base_url")?,))?;
    let key = body.getattr("key")?;
    let submitted = if key.is_truthy()? && key.call_method0("strip")?.is_truthy()? {
        secret.call1((key,))?
    } else {
        py.None().into_bound(py)
    };
    apply_settings(db, body, previous, keys, base, submitted, &encrypt)
}

fn apply_settings<'py>(
    db: &Obj<'py>,
    body: &Obj<'py>,
    previous: &Obj<'py>,
    keys: (String, String),
    base: Obj<'py>,
    submitted: Obj<'py>,
    encrypt: &Obj<'py>,
) -> PyResult<(bool, bool, bool, bool)> {
    let (config, issue) = cleaner_changed_settings(
        previous,
        &base,
        &submitted,
        &body.getattr("forced")?,
        &body.getattr("web")?,
    )?;
    let Some(config) = config else {
        return Err(PyValueError::new_err(match issue {
            Some("address") => "Для другого адреса введите служебный ключ Cleaner заново",
            Some("forced") => "принудительный режим требует адрес и служебный ключ Cleaner",
            _ => "веб только через Cleaner требует адрес и служебный ключ Cleaner",
        }));
    };
    cleaner_store_settings(db, &config, previous, &keys.0, &keys.1, encrypt)?;
    let fields = config.as_any();
    Ok((
        base.ne(previous.get_item("base_url")?)?,
        fields.get_item("key")?.ne(previous.get_item("key")?)?,
        fields.get_item("forced")?.is_truthy()?,
        fields.get_item("web")?.is_truthy()?,
    ))
}

#[pyfunction]
fn cleaner_self_check<'py>(
    response: &Obj<'py>,
    upstream: &Obj<'py>,
    refusal: &Obj<'py>,
    role: String,
) -> PyResult<Dict<'py>> {
    let py = response.py();
    let status = response.getattr("status_code")?.extract::<u16>()?;
    if status == 403 {
        let issue = refusal.call1((response,))?;
        if issue.is_truthy()? && issue.get_item(0)?.eq("client_role")? {
            return Err(PyValueError::new_err(("cleaner_role", role)));
        }
    }
    if matches!(status, 401 | 403) {
        return Err(PyValueError::new_err((
            "cleaner",
            "Cleaner не принял служебный ключ",
        )));
    }
    if !response.getattr("is_success")?.is_truthy()? {
        let message = upstream.call_method1("message", (response,))?;
        let text = if message.is_truthy()? {
            message.extract::<String>()?
        } else {
            format!("Cleaner ответил кодом {status}")
        };
        return Err(PyValueError::new_err(("cleaner", text)));
    }
    let body = upstream.call_method1("json_body", (response,))?;
    let checks = body.call_method1("get", ("checks",))?;
    let checks = if checks.is_instance_of::<PyList>() {
        checks
    } else {
        PyList::empty(py).into_any()
    };
    Ok(obj!(py,"ok"=>body.call_method1("get",("ok",))?.is(PyBool::new(py,true)),"checks"=>checks))
}

#[pyfunction]
fn cleaner_created_context<'py>(
    response: &Obj<'py>,
    json_body: &Obj<'py>,
    words: &Obj<'py>,
    messages: (String, String, String),
) -> PyResult<Obj<'py>> {
    if !response.getattr("is_success")?.is_truthy()? {
        let issue = match response.getattr("status_code")?.extract::<u16>()? {
            401 => ("cleaner_key", messages.0),
            403 => ("cleaner_role", messages.1),
            _ => ("cleaner", words.call1((response,))?.extract()?),
        };
        return Err(PyValueError::new_err(issue));
    }
    let id = json_body.call1((response,))?.call_method1("get", ("id",))?;
    if !cleaner_identifier(&id, 128) {
        return Err(PyValueError::new_err(("cleaner", messages.2)));
    }
    Ok(id)
}

#[pyfunction]
pub(crate) fn cleaner_client_result<'py>(
    response: &Obj<'py>,
    conn: &Obj<'py>,
    auth_message: &Obj<'py>,
    preserve_missing: bool,
    upstream: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let status = response.getattr("status_code")?.extract::<u16>()?;
    if !response.getattr("is_success")?.is_truthy()? {
        let message = match status {
            401 | 403 if auth_message.is_truthy()? => auth_message.clone(),
            401 | 403 => upstream.call_method1("gateway_error", (response, conn))?,
            _ => upstream.call_method1("message", (response,))?,
        };
        let status = if preserve_missing && status == 404 {
            404
        } else if status >= 500 {
            502
        } else {
            409
        };
        let text = if message.is_truthy()? {
            message.extract::<String>()?
        } else {
            "Cleaner отказал: запрос не отправлен".to_owned()
        };
        return Err(PyValueError::new_err((text, status)));
    }
    if status == 204 {
        return Ok(PyDict::new(response.py()).into_any());
    }
    upstream.call_method1("json_body", (response,))
}

#[pyfunction]
pub(super) fn cleaner_prepare_preview<'py>(
    conn: &Obj<'py>,
    shown: &Dict<'py>,
    local: bool,
    fields: PreviewFields<'py>,
    hooks: (Obj<'py>, Obj<'py>, Obj<'py>, f64),
) -> PyResult<(Obj<'py>, Dict<'py>)> {
    let (item_id, snap, model, messages, remote) = fields;
    let (snapshot, preview_type, now, lifetime) = hooks;
    if snapshot.call1((conn,))?.ne(&snap)? {
        return Err(PyValueError::new_err((
            "Подключение изменилось: проверьте запрос ещё раз",
            409,
        )));
    }
    let receipt = shown.call_method1("get", ("receipt",))?;
    if !receipt.is_instance_of::<PyString>() {
        return Err(PyValueError::new_err((
            "Cleaner вернул неверный предпросмотр",
            502,
        )));
    }
    let result = match cleaner_preview_fields(shown, local) {
        Ok(fields) => fields,
        Err(err) if err.is_instance_of::<PyValueError>(shown.py()) => {
            return Err(PyValueError::new_err((
                err.value(shown.py()).str()?.to_string(),
                502,
            )));
        }
        Err(err) => return Err(err),
    };
    let expires = now.call0()?.extract::<f64>()? + lifetime;
    let preview = preview_type.call1((
        conn.getattr("user_id")?,
        item_id,
        conn,
        snap,
        model,
        messages,
        remote,
        receipt,
        expires,
    ))?;
    if local {
        preview.setattr("route", "local")?;
        preview.setattr(
            "local_model",
            result.as_any().get_item("destination")?.get_item("model")?,
        )?;
    }
    Ok((preview, result))
}

#[pyfunction]
pub(super) fn cleaner_add_ticket<'py>(
    tickets: &Dict<'py>,
    preview: &Obj<'py>,
    now: &Obj<'py>,
    per_user: usize,
    maximum: usize,
    new: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    if !cleaner_ticket_space(tickets, preview, now, per_user, maximum)? {
        return Ok(None);
    }
    let ticket = new.call0()?.getattr("hex")?;
    tickets.set_item(&ticket, preview)?;
    Ok(Some(ticket))
}

#[pyfunction]
pub(crate) fn cleaner_send_request<'py>(
    preview: &Obj<'py>,
    snapshot: &Obj<'py>,
) -> PyResult<Option<(String, Dict<'py>)>> {
    if snapshot
        .call1((preview.getattr("conn")?,))?
        .ne(preview.getattr("snapshot")?)?
    {
        return Ok(None);
    }
    let path = if preview.getattr("route")?.eq("local")? {
        "local-requests"
    } else {
        "requests"
    };
    let url = format!("/chats/{}/{path}/send", preview.getattr("remote_id")?);
    Ok(Some((
        url,
        obj!(preview.py(),"receipt"=>preview.getattr("receipt")?),
    )))
}

#[pyfunction]
pub(super) fn cleaner_events_url<'py>(
    conn: &Obj<'py>,
    remote: &Obj<'py>,
    answer: &Obj<'py>,
) -> PyResult<Option<(Obj<'py>, String)>> {
    let id = answer.call_method1("get", ("item_id",))?;
    if !id.is_instance_of::<PyString>() || !id.call_method0("isalnum")?.is_truthy()? {
        return Ok(None);
    }
    let url = format!(
        "{}/api/v1/chats/{remote}/answers/{id}/events",
        conn.getattr("base_url")?
    );
    Ok(Some((id, url)))
}

#[pyfunction]
pub(super) fn cleaner_workspace_address<'py>(
    cfg: &Obj<'py>,
    address: &Obj<'py>,
    url: &Obj<'py>,
    allowed: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    if !address.is_truthy()?
        || url
            .call1((address,))?
            .eq(url.call1((cfg.getattr("issuer")?,))?)?
        || !allowed.call1((address,))?.is_truthy()?
    {
        return Ok(PyString::new(cfg.py(), "").into_any());
    }
    Ok(address.clone())
}

#[pyfunction]
pub(super) fn cleaner_manual_credentials<'py>(
    request: &Obj<'py>,
    uid: &Obj<'py>,
    automatic: &Obj<'py>,
    hooks: Triple<'py>,
) -> PyResult<Option<Triple<'py>>> {
    let (studio_token, active, secret) = hooks;
    if automatic.is_truthy()? {
        return Ok(Some((
            automatic.clone(),
            studio_token.call1((request, automatic))?,
            uid.py().None().into_bound(uid.py()),
        )));
    }
    let row = active.call1((uid,))?;
    if row.is_none() {
        return Ok(None);
    }
    Ok(Some((
        row.get_item("base_url")?,
        secret.call1((&row,))?,
        row,
    )))
}

#[pyfunction]
pub(crate) fn cleaner_manual_settings<'py>(
    uid: &Obj<'py>,
    body: &Obj<'py>,
    connections: &Obj<'py>,
    url: &Obj<'py>,
    active: &Obj<'py>,
    secret: &Obj<'py>,
) -> PyResult<Triple<'py>> {
    let py = uid.py();
    let raw = connections.call_method1("check_base_url", ("openai", body.getattr("base_url")?))?;
    connections.call_method1("_check_cleaner", ("openai", &raw, PyList::empty(py)))?;
    let address = url.call1((raw,))?.str()?.call_method1("rstrip", ("/",))?;
    let current = active.call1((uid,))?;
    let submitted = body.getattr("key")?;
    let token = if submitted.call_method0("strip")?.is_truthy()?
        || current.is_none()
        || current.get_item("base_url")?.ne(&address)?
    {
        connections.call_method1("check_token", (submitted,))?
    } else {
        secret.call1((&current,))?
    };
    Ok((address, token, current))
}

#[pyfunction]
pub(crate) fn cleaner_manual_draft<'py>(
    db: &Obj<'py>,
    identifier: &Obj<'py>,
    uid: &Obj<'py>,
    created: &Obj<'py>,
    credentials: Triple<'py>,
    studio: &Obj<'py>,
    security: &Obj<'py>,
) -> PyResult<(Dict<'py>, Obj<'py>)> {
    let (base, _, access) = credentials;
    let body = obj!(db.py(),"id"=>identifier);
    let (connection, encrypted) = if access.is_none() {
        let deletion = format!("sd1_{}", security.call_method0("new_token")?);
        let encrypted = security.call_method1("encrypt", (&deletion,))?;
        body.set_item(
            "cleanup_digest",
            security.call_method1("digest", (deletion,))?,
        )?;
        (studio.clone(), encrypted)
    } else {
        (access.get_item("id")?.neg()?, access.get_item("token_enc")?)
    };
    cleaner_begin_manual(
        db,
        identifier,
        uid,
        &connection,
        (base, encrypted.clone()),
        created,
    )?;
    Ok((body, encrypted))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<CleanerPreview>()?;
    responses::register(m)?;
    m.add_function(wrap_pyfunction!(cleaner_connection, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_address, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_apply_settings, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_self_check, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_created_context, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_client_result, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_prepare_preview, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_add_ticket, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_send_request, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_events_url, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_workspace_address, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_manual_credentials, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_manual_settings, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_manual_draft, m)?)?;
    Ok(())
}
