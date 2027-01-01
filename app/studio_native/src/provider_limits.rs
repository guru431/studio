//! Получатель запроса, чтение токена после сверки маршрута и ошибки провайдера.
use crate::{connection_state::connection_recipient, provider_cards::provider_key, sqlite::Obj};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;
type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
pub(super) fn provider_requested_count<'py>(
    wanted: Obj<'py>,
    sections: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    if !wanted.is_none() && wanted.len()? > sections.len()? {
        return Err(PyValueError::new_err("разделов больше, чем их есть"));
    }
    Ok(wanted)
}

#[pyfunction]
pub(super) fn provider_destination_current<'py>(
    conn: &Obj<'py>,
    get: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<bool> {
    let py = conn.py();
    let check = || -> PyResult<bool> {
        let current = get.call(
            (conn.getattr("user_id")?, conn.getattr("id")?),
            Some(&obj!(py,"gate"=>false)),
        )?;
        let model = py.None().into_bound(py);
        connection_recipient(&current, &model)?
            .as_any()
            .eq(connection_recipient(conn, &model)?)
    };
    match check() {
        Err(err) if err.matches(py, error)? => Ok(false),
        result => result,
    }
}

#[pyfunction]
pub(super) fn provider_secret_for_request<'py>(
    db: &Obj<'py>,
    conn: &Obj<'py>,
    address: &Obj<'py>,
    route: bool,
    cleaner: &Obj<'py>,
    crypto: (Obj<'py>, Obj<'py>),
    upstream: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = db.py();
    let (decrypt, invalid) = crypto;
    let (changed, encrypted) = provider_key(
        db,
        conn,
        address,
        route,
        &cleaner.getattr("routes")?,
        &cleaner.getattr("forced")?,
        &cleaner.getattr("is_external")?,
    )?;
    if let Some(reason) = changed {
        let fields = obj!(py,"deleted"=>reason=="deleted","route"=>reason=="route");
        return Err(PyErr::from_value(upstream.call_method(
            "ConnectionChanged",
            (conn,),
            Some(&fields),
        )?));
    }
    match decrypt.call1((encrypted,)) {
        Err(err) if err.matches(py, invalid)? => {
            let text = format!("подключение {}: токен не расшифрован", conn.getattr("id")?);
            Err(PyErr::from_value(
                upstream.call_method1("UpstreamRefused", (text, "token"))?,
            ))
        }
        result => result,
    }
}

#[pyfunction]
pub(super) fn provider_browser_allowed(
    base: &Obj<'_>,
    parse: &Obj<'_>,
    local: &Obj<'_>,
) -> PyResult<bool> {
    let url = parse.call1((base,))?;
    Ok(url.getattr("scheme")?.eq("https")? || local.contains(url.getattr("host")?)?)
}

#[pyfunction]
pub(super) fn provider_address<'py>(
    base: &Obj<'py>,
    parse: &Obj<'py>,
    ports: &Obj<'py>,
) -> PyResult<Four<'py>> {
    let url = parse.call1((base,))?;
    let scheme = url.getattr("scheme")?;
    let mut port = url.getattr("port")?;
    if !port.is_truthy()? {
        port = ports.call_method1("get", (&scheme,))?;
    }
    Ok((scheme, url.getattr("host")?, port, url.getattr("path")?))
}

#[pyfunction]
pub(super) fn provider_model_access(
    conn: &Obj<'_>,
    dropped: &Obj<'_>,
    refused: &Obj<'_>,
    upstream: &Obj<'_>,
    error: &Obj<'_>,
) -> PyResult<()> {
    if dropped.call1((conn,))?.is_truthy()? {
        let text = format!(
            "подключение {}: адрес не из списка администратора",
            conn.getattr("id")?
        );
        return Err(PyErr::from_value(
            refused.call1((conn, upstream.call1((text,))?))?,
        ));
    }
    if !conn.getattr("proxied")?.is_truthy()? {
        let detail = obj!(conn.py(),"code"=>"direct","message"=>"список моделей прямого подключения берёт браузер");
        return Err(PyErr::from_value(error.call1((409, detail))?));
    }
    Ok(())
}

#[pyfunction]
pub(crate) fn provider_model_data<'py>(
    conn: &Obj<'py>,
    response: &Obj<'py>,
    upstream: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    if !response.getattr("is_success")?.is_truthy()? {
        let detail = obj!(conn.py(),"code"=>"upstream","message"=>upstream.call_method1("gateway_error",(response,conn))?);
        return Err(PyErr::from_value(error.call1((502, detail))?));
    }
    upstream
        .call_method1("json_body", (response,))?
        .call_method1("get", ("data",))
}

#[pyfunction]
fn provider_failure_message(
    exc: &Obj<'_>,
    conn: &Obj<'_>,
    upstream: &Obj<'_>,
    unreachable: &Obj<'_>,
) -> PyResult<String> {
    if exc.is_instance(&upstream.getattr("ConnectionChanged")?)? {
        return Ok(if exc.getattr("deleted")?.is_truthy()? {
            "подключение удалено — откройте заново"
        } else {
            "подключение изменено — откройте заново"
        }
        .to_owned());
    }
    if conn.getattr("routed")?.is_truthy()? {
        return unreachable.call1((exc, conn))?.extract();
    }
    upstream
        .call_method1("refused_words", (exc, conn))?
        .extract()
}

#[pyfunction]
fn provider_previous_probes<'py>(snap: &Obj<'py>, read: &Obj<'py>) -> PyResult<Obj<'py>> {
    let value = read.call1((snap,))?;
    if value.is_truthy()? {
        let probes = value.call_method1("get", ("probes",))?;
        if probes.is_truthy()? {
            return Ok(probes);
        }
    }
    Ok(PyDict::new(snap.py()).into_any())
}

#[pyfunction]
pub(super) fn owui_bad_shape<'py>(version: &Obj<'py>) -> PyResult<Bound<'py, PyDict>> {
    let name = if version.is_truthy()? {
        format!("Open WebUI {version}")
    } else {
        "Open WebUI".to_owned()
    };
    Ok(
        obj!(version.py(),"code"=>"owui_shape","message"=>format!("{name} ответил не так, как ожидает Студия")),
    )
}

#[pyfunction]
pub(super) fn owui_response_status<'py>(
    status: u16,
    missing: &Obj<'py>,
    issues: (Obj<'py>, Obj<'py>, Obj<'py>),
) -> Option<(u16, Obj<'py>)> {
    match status {
        401 | 403 | 404 if !missing.is_none() => Some((404, missing.clone())),
        429 => Some((429, issues.0)),
        500.. => Some((503, issues.1)),
        400 | 413 | 422 if !missing.is_none() => Some((422, issues.2)),
        _ => None,
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(provider_requested_count, m)?)?;
    m.add_function(wrap_pyfunction!(provider_destination_current, m)?)?;
    m.add_function(wrap_pyfunction!(provider_secret_for_request, m)?)?;
    m.add_function(wrap_pyfunction!(provider_browser_allowed, m)?)?;
    m.add_function(wrap_pyfunction!(provider_address, m)?)?;
    m.add_function(wrap_pyfunction!(provider_model_access, m)?)?;
    m.add_function(wrap_pyfunction!(provider_model_data, m)?)?;
    m.add_function(wrap_pyfunction!(provider_failure_message, m)?)?;
    m.add_function(wrap_pyfunction!(provider_previous_probes, m)?)?;
    m.add_function(wrap_pyfunction!(owui_bad_shape, m)?)?;
    m.add_function(wrap_pyfunction!(owui_response_status, m)?)?;
    Ok(())
}
