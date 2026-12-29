//! Профили, разрешённые модели и ограничения до отправки платной пробы.
use crate::{
    agent_json::json_encode,
    connection_rules::{gateway_problem, via_problem},
    connection_state::connection_record,
    diagnostics::{probe_refused, probe_route, probe_urls},
    generation::thinking_mode,
    history_sources::provider_presets,
    provider_store::provider_preset,
    providers::{connection_sections, effort_params},
    section_links::{accepted_sections, section_denial},
    sqlite::Obj,
    tool_models::preset_items,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};

type Pair<'py> = (Obj<'py>, Obj<'py>);
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Issue = Option<(&'static str, &'static str)>;

#[pyfunction]
fn provider_route_record<'py>(
    row: &Obj<'py>,
    owner: &Obj<'py>,
    sections: &Obj<'py>,
    factory: &Obj<'py>,
    allowed: &Obj<'py>,
    routed: &Obj<'py>,
    replace: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let proxied = allowed.call1((row.get_item("base_url")?,))?.is_truthy()?;
    let conn = connection_record(row, owner, sections, proxied, factory)?;
    if routed.call1((&conn,))?.is_truthy()? {
        return replace.call(
            (conn,),
            Some(&obj!(row.py(),"routed"=>true,"proxied"=>true)),
        );
    }
    Ok(conn)
}

#[pyfunction]
fn provider_filter<'py>(
    uid: &Obj<'py>,
    gate: bool,
    shared: &Obj<'py>,
) -> PyResult<(String, Bound<'py, PyTuple>)> {
    if uid.is_none() || !gate {
        return Ok((String::new(), PyTuple::empty(uid.py())));
    }
    let (clause, args): (String, Bound<PyTuple>) = shared
        .call1((uid, "connection", "connections.id"))?
        .extract()?;
    Ok((format!(" AND {clause}"), args))
}

#[pyfunction]
fn provider_section_request<'py>(
    kind: &str,
    wanted: &Obj<'py>,
    s06: bool,
    kinds: &Obj<'py>,
    native: &Obj<'py>,
    order: &Bound<'py, PyTuple>,
) -> PyResult<List<'py>> {
    if !kinds.contains(kind)? {
        return Err(PyValueError::new_err((
            "kind",
            "вид подключения — openai или srvllm",
        )));
    }
    let supported = if s06 {
        native.clone()
    } else {
        kinds.get_item(kind)?
    };
    match connection_sections(wanted, &supported, order) {
        Err(err) if err.is_instance_of::<PyValueError>(wanted.py()) => Err(PyValueError::new_err(
            ("sections", err.value(wanted.py()).str()?.to_string()),
        )),
        result => result,
    }
}

fn unsupported(wanted: &Obj<'_>, supported: &Obj<'_>) -> PyResult<bool> {
    for section in wanted.try_iter()? {
        if !supported.contains(section?)? {
            return Ok(true);
        }
    }
    Ok(false)
}

#[pyfunction]
fn provider_gateway_issue<'py>(
    kind: &str,
    base: &Obj<'py>,
    cleaner: bool,
    s06: bool,
    wanted: &Obj<'py>,
    supported: &Obj<'py>,
    hooks: Pair<'py>,
) -> PyResult<Issue> {
    let listed = hooks.0.call1((base,))?.is_truthy()?;
    let path = hooks.1.call1((base,))?.getattr("path")?;
    Ok(gateway_problem(
        kind,
        cleaner,
        s06,
        listed,
        path.extract()?,
        unsupported(wanted, supported)?,
    ))
}

#[pyfunction]
fn provider_routing_issue(
    kind: &str,
    base: &Obj<'_>,
    cleaner: bool,
    s06: bool,
    wanted: &Obj<'_>,
    supported: &Obj<'_>,
    outside: &Obj<'_>,
) -> PyResult<Issue> {
    let external = kind == "openai" && !cleaner && !s06 && outside.call1((base,))?.is_truthy()?;
    Ok(via_problem(
        kind,
        cleaner,
        s06,
        external,
        unsupported(wanted, supported)?,
    ))
}

#[pyfunction]
fn provider_supported_sections<'py>(
    conn: &Obj<'py>,
    order: &Obj<'py>,
    native: &Obj<'py>,
    kinds: &Obj<'py>,
    cleaner: &Obj<'py>,
) -> PyResult<List<'py>> {
    let allowed = if conn.getattr("s06")?.is_truthy()? {
        native.clone()
    } else {
        kinds.get_item(conn.getattr("kind")?)?
    };
    let routed = conn.getattr("cleaner")?.is_truthy()? || conn.getattr("routed")?.is_truthy()?;
    accepted_sections(order, &allowed, routed, cleaner)
}

#[pyfunction]
fn provider_link_issue(
    conn: &Obj<'_>,
    section: &str,
    cleaner: &Obj<'_>,
    names: &Obj<'_>,
    server: &Obj<'_>,
    refuse: &Obj<'_>,
    accepts: &Obj<'_>,
) -> PyResult<Option<(&'static str, String)>> {
    if !cleaner.contains(section)? {
        refuse.call1((conn, section, ""))?;
    }
    section_denial(
        conn,
        section,
        accepts.call1((conn,))?.cast()?,
        names,
        server,
    )
}

#[pyfunction]
fn provider_effort_enabled(
    conn: &Obj<'_>,
    profile: &Obj<'_>,
    providers: &Obj<'_>,
) -> PyResult<bool> {
    Ok(!conn.getattr("cleaner")?.is_truthy()?
        && !conn.getattr("routed")?.is_truthy()?
        && providers.contains(profile.call1((conn,))?)?)
}

#[pyfunction]
fn provider_effort_fields<'py>(
    conn: &Obj<'py>,
    level: &Obj<'py>,
    profile: &Obj<'py>,
    providers: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    if level.is_none() || !provider_effort_enabled(conn, profile, providers)? {
        return Ok(PyDict::new(conn.py()));
    }
    effort_params(profile.call1((conn,))?.extract()?, level)
}

#[pyfunction]
fn provider_thinking_mode(
    conn: &Obj<'_>,
    model: &str,
    local: bool,
    spark: &Obj<'_>,
    url: &Obj<'_>,
    profile: &Obj<'_>,
) -> PyResult<&'static str> {
    if conn.getattr("cleaner")?.is_truthy()? {
        return Ok("");
    }
    let base = conn.getattr("base_url")?;
    let local = local || base.eq(spark)?;
    let host = url.call1((base,))?.getattr("host")?;
    Ok(thinking_mode(
        model,
        host.extract()?,
        profile.call1((conn,))?.extract()?,
        conn.getattr("s06")?.is_truthy()?,
        local,
    ))
}

#[pyfunction]
fn provider_probe_urls(
    conn: &Obj<'_>,
    slot_url: &Obj<'_>,
    models_url: &Obj<'_>,
    profile: &Obj<'_>,
) -> PyResult<Vec<String>> {
    let slot = if conn.getattr("kind")?.eq("srvllm")? {
        Some(slot_url.call1((conn, "/models"))?.extract()?)
    } else {
        None
    };
    let models = models_url.call1((conn,))?.extract()?;
    let router = slot.is_none() && profile.call1((conn,))?.eq("openrouter")?;
    Ok(probe_urls(models, slot, router))
}

#[pyfunction]
fn provider_unreachable_routes<'py>(
    urls: &Obj<'py>,
    url: &Obj<'py>,
    words: &str,
) -> PyResult<List<'py>> {
    let py = urls.py();
    let routes = PyList::empty(py);
    for address in urls.try_iter()? {
        let path = url.call1((address?,))?.getattr("path")?;
        routes.append(probe_route(
            py,
            path.extract()?,
            None,
            None,
            py.None().bind(py),
            Some(words),
        )?)?;
    }
    Ok(routes)
}

#[pyfunction]
fn provider_probe_models<'py>(conn: &Obj<'py>, links: &Obj<'py>) -> PyResult<List<'py>> {
    let models = PyList::empty(conn.py());
    for link in links.try_iter()? {
        let link = link?;
        if link
            .getattr("connection")?
            .getattr("id")?
            .eq(conn.getattr("id")?)?
        {
            for model in link.getattr("models")?.try_iter()? {
                models.append(model?)?;
            }
            break;
        }
    }
    Ok(models)
}

#[pyfunction]
fn provider_probe_refusal(
    response: &Obj<'_>,
    keys: &Dict<'_>,
    message: &Obj<'_>,
) -> PyResult<String> {
    let status = response.getattr("status_code")?.extract::<u16>()?;
    let reason = if keys.contains(status)? {
        None
    } else {
        message.call1((response,))?.extract::<Option<String>>()?
    };
    probe_refused(status, keys, reason.as_deref())
}

#[pyfunction]
pub(super) fn provider_probe_gate(
    conn: &Obj<'_>,
    model: &Obj<'_>,
    dropped: &Obj<'_>,
    local: &Obj<'_>,
    forced: &Obj<'_>,
    check: &Obj<'_>,
) -> PyResult<bool> {
    if conn.getattr("kind")?.eq("srvllm")? {
        return Err(PyValueError::new_err((
            "srvllm",
            "у шлюза srvllm пробного ответа нет: он занял бы карту",
        )));
    }
    if conn.getattr("cleaner")?.is_truthy()? {
        return Err(PyValueError::new_err((
            "cleaner",
            "Пробный ответ Cleaner — через предпросмотр в чате",
        )));
    }
    if dropped.call1((conn,))?.is_truthy()? {
        return Ok(false);
    }
    if !conn.getattr("proxied")?.is_truthy()? {
        return Err(PyValueError::new_err((
            "direct",
            "пробный ответ прямого подключения отправляет браузер",
        )));
    }
    if local.call1((conn, model))?.is_truthy()? {
        return Err(PyValueError::new_err((
            "srvllm",
            "пробный ответ локальной модели занял бы карту",
        )));
    }
    forced.call1((conn, "chat", model))?;
    check.call1((conn, model))?;
    Ok(true)
}

#[pyfunction]
pub(super) fn provider_record_probe<'py>(
    conn: &Obj<'py>,
    snap: &Obj<'py>,
    model: &Obj<'py>,
    result: &Dict<'py>,
    now: &Obj<'py>,
    report: &Obj<'py>,
    save: &Obj<'py>,
) -> PyResult<Option<Dict<'py>>> {
    result.set_item("at", now.call0()?)?;
    result.set_item("source", "server")?;
    let probes = PyDict::new(conn.py());
    probes.set_item(model, result)?;
    let built = report.call1((conn, snap, "server", probes))?;
    if !save.call1((snap, &built))?.is_truthy()? {
        return Ok(None);
    }
    Ok(Some(obj!(conn.py(),"passport"=>built,"probe"=>result)))
}

#[pyfunction]
fn provider_saved_presets<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    section: &Obj<'py>,
) -> PyResult<List<'py>> {
    preset_items(&provider_presets(db, uid, section)?.call_method0("fetchall")?)
}

#[pyfunction]
fn provider_write_preset<'py>(
    db: &Obj<'py>,
    uid: i64,
    section: &str,
    name: &Obj<'py>,
    values: &Obj<'py>,
    maximum: usize,
    hooks: Pair<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let params = json_encode(values, false, true, false, None, None)?;
    provider_preset(
        db,
        uid,
        section,
        name,
        (params, hooks.0.call0()?),
        maximum,
        &hooks.1,
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(provider_route_record, m)?)?;
    m.add_function(wrap_pyfunction!(provider_filter, m)?)?;
    m.add_function(wrap_pyfunction!(provider_section_request, m)?)?;
    m.add_function(wrap_pyfunction!(provider_gateway_issue, m)?)?;
    m.add_function(wrap_pyfunction!(provider_routing_issue, m)?)?;
    m.add_function(wrap_pyfunction!(provider_supported_sections, m)?)?;
    m.add_function(wrap_pyfunction!(provider_link_issue, m)?)?;
    m.add_function(wrap_pyfunction!(provider_effort_enabled, m)?)?;
    m.add_function(wrap_pyfunction!(provider_effort_fields, m)?)?;
    m.add_function(wrap_pyfunction!(provider_thinking_mode, m)?)?;
    m.add_function(wrap_pyfunction!(provider_probe_urls, m)?)?;
    m.add_function(wrap_pyfunction!(provider_unreachable_routes, m)?)?;
    m.add_function(wrap_pyfunction!(provider_probe_models, m)?)?;
    m.add_function(wrap_pyfunction!(provider_probe_refusal, m)?)?;
    m.add_function(wrap_pyfunction!(provider_probe_gate, m)?)?;
    m.add_function(wrap_pyfunction!(provider_record_probe, m)?)?;
    m.add_function(wrap_pyfunction!(provider_saved_presets, m)?)?;
    m.add_function(wrap_pyfunction!(provider_write_preset, m)?)?;
    Ok(())
}
