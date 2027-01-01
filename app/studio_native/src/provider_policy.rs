//! Итоговые проверки подключения, разделы и публикация результатов браузера.
use crate::{
    agent_json::{json_decode, json_encode},
    connection_rules::{endpoint_problem, provider_problem, section_changes, section_overview},
    connection_state::{section_ready, section_resolve},
    history_sources::{linked_model_options, linked_models},
    probes::probe_snapshot,
    provider_checks::{ModelRules, provider_browser_report},
    section_edits::edit_model,
    section_links::transcript_choices,
    sections::{section_catalog, slot_models},
    sqlite::Obj,
    text::trim,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub(super) fn provider_endpoint(
    kind: &str,
    text: &str,
    upstream: &Obj<'_>,
    paths: &Dict<'_>,
    local_hosts: &Obj<'_>,
) -> PyResult<String> {
    let raw = trim(text).trim_end_matches('/');
    let url = upstream.call_method1("_parse", (raw,))?;
    if let Some(issue) = endpoint_problem(raw, &url, &upstream.getattr("DEFAULT_PORTS")?, false)? {
        return Err(PyValueError::new_err(issue));
    }
    let listed = upstream.call_method1("is_allowed", (raw,))?.is_truthy()?;
    let named = listed && upstream.call_method1("named", (&url,))?.is_truthy()?;
    if let Some(issue) = provider_problem(kind, &url, listed, named, paths, local_hosts)? {
        return Err(PyValueError::new_err(issue));
    }
    Ok(raw.to_owned())
}

#[pyfunction]
pub(super) fn provider_dropped(conn: &Obj<'_>, direct: &Obj<'_>) -> PyResult<bool> {
    Ok(!conn.getattr("proxied")?.is_truthy()?
        && (conn.getattr("server_only")?.is_truthy()?
            || conn.getattr("kind")?.eq("srvllm")?
            || conn.getattr("s06")?.is_truthy()?
            || !direct.call1((conn.getattr("base_url")?,))?.is_truthy()?))
}

#[pyfunction]
pub(super) fn provider_direct_token<'py>(
    conn: &Obj<'py>,
    direct: &Obj<'py>,
    token: &Obj<'py>,
    urls: Pair<'py>,
) -> PyResult<Option<Dict<'py>>> {
    if conn.getattr("shared")?.is_truthy()?
        || conn.getattr("proxied")?.is_truthy()?
        || provider_dropped(conn, direct)?
    {
        return Ok(None);
    }
    Ok(Some(
        obj!(conn.py(),"token"=>token.call1((conn,))?, "chat_url"=>urls.0.call1((conn,))?, "models_url"=>urls.1.call1((conn,))?),
    ))
}

#[pyfunction]
pub(super) fn provider_local_models<'py>(
    conn: &Obj<'py>,
    models: &Obj<'py>,
    spark_url: &Obj<'py>,
    external: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let spark = conn.getattr("kind")?.eq("openai")? && conn.getattr("base_url")?.eq(spark_url)?;
    let local = transcript_choices(conn, models, spark)?;
    if !local.is_empty() && external.call1((conn,))?.is_truthy()? {
        return Ok(PyList::empty(conn.py()));
    }
    Ok(local)
}

#[pyfunction]
pub(super) fn provider_readiness<'py>(
    snapshot: &Obj<'py>,
    servers: &Obj<'py>,
    dropped: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let pairs = PyList::empty(snapshot.py());
    for row in snapshot.try_iter()? {
        let row = row?;
        pairs.append((row.get_item(0)?, row.get_item(2)?))?;
    }
    section_ready(&pairs, servers, dropped)
}

fn unlisted_error(conn: &Obj<'_>, unlisted: &Obj<'_>) -> PyResult<PyErr> {
    Ok(PyValueError::new_err((
        "server",
        unlisted.call1((conn,))?.extract::<String>()?,
        409,
    )))
}

#[pyfunction]
pub(super) fn provider_model<'py>(
    section: &str,
    available: &Obj<'py>,
    chosen: &Obj<'py>,
    conn_id: &Obj<'py>,
    model: &Obj<'py>,
    rules: Pair<'py>,
    checks: Triple<'py>,
) -> PyResult<Pair<'py>> {
    let (names, servers) = rules;
    let (dropped, unlisted, refuse) = checks;
    let (conn, model) = section_resolve(
        available,
        chosen.extract()?,
        conn_id,
        model,
        names.get_item(section)?.extract()?,
    )?;
    if servers.contains(section)? && !conn.getattr("proxied")?.is_truthy()?
        || dropped.call1((&conn,))?.is_truthy()?
    {
        return Err(unlisted_error(&conn, &unlisted)?);
    }
    refuse.call1((&conn, section, &model))?;
    Ok((conn, model))
}

#[pyfunction]
pub(super) fn provider_default_check<'py>(
    db: &Obj<'py>,
    conn: &Obj<'py>,
    section: &Obj<'py>,
    model: &Obj<'py>,
    dropped: &Obj<'py>,
    unlisted: &Obj<'py>,
) -> PyResult<()> {
    if conn.getattr("shared")?.is_truthy()? && dropped.call1((conn,))?.is_truthy()? {
        return Err(unlisted_error(conn, unlisted)?);
    }
    let row = linked_models(
        db,
        &conn.getattr("owner_id")?,
        section,
        &conn.getattr("id")?,
    )?;
    if row.is_none() || !json_decode(&row.get_item("models")?)?.contains(model)? {
        return Err(PyValueError::new_err((
            "model",
            "по умолчанию — только отмеченная модель",
        )));
    }
    Ok(())
}

#[pyfunction]
pub(super) fn provider_relink<'py>(
    uid: &Obj<'py>,
    cid: &Obj<'py>,
    wanted: &Obj<'py>,
    order: Vec<String>,
    check: &Obj<'py>,
    current: &Obj<'py>,
    actions: Pair<'py>,
) -> PyResult<()> {
    for section in wanted.try_iter()? {
        check.call1((section?,))?;
    }
    let (removed, added) = section_changes(order, &current.call1((uid, cid))?, wanted)?;
    for (sections, apply) in [(removed, actions.0), (added, actions.1)] {
        for section in sections {
            apply.call1((uid, section, cid))?;
        }
    }
    Ok(())
}

#[pyfunction]
pub(super) fn provider_edit_options<'py>(
    db: &Obj<'py>,
    conn: &Obj<'py>,
    section: &str,
    body: &Obj<'py>,
    limit: usize,
    hooks: Triple<'py>,
) -> PyResult<()> {
    let py = db.py();
    let (clean, admin, external) = hooks;
    if conn.getattr("cleaner")?.is_truthy()? || conn.getattr("routed")?.is_truthy()? {
        return Err(PyValueError::new_err((
            "kind",
            "параметры моделей задаются в Cleaner",
        )));
    }
    let model = clean
        .call1((PyList::new(py, [body.getattr("model")?])?,))?
        .get_item(0)?;
    let fields = body.getattr("options")?;
    let fields = if fields.is_none() {
        None
    } else {
        Some(
            fields
                .call_method("model_dump", (), Some(&obj!(py,"exclude_defaults"=>true)))?
                .cast_into::<PyDict>()?,
        )
    };
    let allowed = admin.call1((conn.getattr("owner_id")?,))?.is_truthy()?;
    let all = match edit_model(
        conn,
        section,
        &model,
        fields.as_ref(),
        limit,
        allowed,
        &external,
    ) {
        Ok(all) => all,
        Err(err) if err.is_instance_of::<PyValueError>(py) => {
            let args = err.value(py).getattr("args")?;
            let message = args.get_item(0)?.extract::<String>()?;
            if args.len()? == 2 {
                return Err(PyValueError::new_err((
                    "model",
                    message,
                    args.get_item(1)?.extract::<i64>()?,
                )));
            }
            return Err(PyValueError::new_err(("model", message)));
        }
        Err(err) => return Err(err),
    };
    linked_model_options(
        db,
        &json_encode(&all, false, true, false, None, None)?,
        &conn.getattr("id")?,
    )
}

#[pyfunction]
pub(super) fn provider_catalog(
    conn: &Obj<'_>,
    section: &str,
    get_options: &Obj<'_>,
) -> PyResult<Option<Vec<String>>> {
    if conn.getattr("s06")?.is_truthy()? && matches!(section, "chat" | "translate") {
        return Ok(None);
    }
    let options = get_options.call1((conn, section))?;
    let items = section_catalog(options.cast()?, &options)?;
    Ok((!items.is_empty()).then_some(items))
}

#[pyfunction]
pub(super) fn provider_discovered<'py>(
    conn: &Obj<'py>,
    section: &str,
    ids: Obj<'py>,
    get_options: &Obj<'py>,
    discovered: &Obj<'py>,
) -> PyResult<Vec<String>> {
    let options = get_options.call1((conn, section))?.cast_into::<PyDict>()?;
    let ids = if conn.getattr("kind")?.eq("srvllm")? && matches!(section, "photo" | "video") {
        let sibling = if section == "photo" { "video" } else { "photo" };
        let other = get_options.call1((conn, sibling))?;
        let ids = slot_models(ids.extract()?, &options, other.cast()?)?;
        PyList::new(conn.py(), ids)?.into_any()
    } else {
        ids
    };
    section_catalog(&options, &discovered.call1((conn, section, ids))?)
}

#[pyfunction]
pub(super) fn provider_section_card<'py>(
    uid: &Obj<'py>,
    section: &str,
    links: &Obj<'py>,
    chosen: &Obj<'py>,
    passport: bool,
    names: &Dict<'py>,
    card: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let cards = PyList::empty(uid.py());
    for link in links.try_iter()? {
        cards.append(card.call1((uid, section, link?, passport))?)?;
    }
    section_overview(section, names, &cards, chosen)
}

#[pyfunction]
pub(super) fn provider_summary<'py>(
    uid: &Obj<'py>,
    snapshot: &Obj<'py>,
    passport: bool,
    names: &Dict<'py>,
    card: &Obj<'py>,
    cleaner: &Obj<'py>,
    configured: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let items = PyList::empty(uid.py());
    for row in snapshot.try_iter()? {
        let (section, links, chosen): Triple = row?.extract()?;
        items.append(provider_section_card(
            uid,
            section.extract()?,
            &links,
            &chosen,
            passport,
            names,
            card,
        )?)?;
    }
    let allowed = PyList::empty(uid.py());
    if configured.call0()?.is_truthy()? {
        for section in cleaner.try_iter()? {
            allowed.append(section?)?;
        }
    }
    Ok(obj!(uid.py(),"sections"=>items,"cleaner_sections"=>allowed))
}

#[pyfunction]
fn provider_submit_report<'py>(
    conn: &Obj<'py>,
    body: &Obj<'py>,
    connections: &Obj<'py>,
    rules: ModelRules,
    hooks: (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>),
) -> PyResult<(&'static str, Option<Dict<'py>>)> {
    let (check, now, profile, found_of) = hooks;
    if conn.getattr("proxied")?.is_truthy()?
        || connections.call_method1("dropped", (conn,))?.is_truthy()?
    {
        return Ok(("server", None));
    }
    let probes = body.getattr("probes")?.extract::<Option<Dict>>()?;
    if let Some(ref probes) = probes {
        for (model, _) in probes {
            check.call1((conn, model))?;
        }
    }
    let fresh = probe_snapshot(probes.as_ref(), &now)?;
    let snap = connections.call_method1("snapshot", (conn,))?;
    let previous = connections
        .call_method1("passport_at", (&snap,))?
        .extract::<Option<Dict>>()?;
    let (built, found, result) = provider_browser_report(
        conn,
        body,
        previous.as_ref(),
        &fresh,
        rules,
        (now, profile, found_of),
    )?;
    if !connections
        .call_method1("save_passport", (snap, &built))?
        .is_truthy()?
    {
        return Ok(("changed", None));
    }
    Ok((
        result,
        Some(obj!(conn.py(),"passport"=>built,"found"=>found)),
    ))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(provider_endpoint, m)?)?;
    m.add_function(wrap_pyfunction!(provider_dropped, m)?)?;
    m.add_function(wrap_pyfunction!(provider_direct_token, m)?)?;
    m.add_function(wrap_pyfunction!(provider_local_models, m)?)?;
    m.add_function(wrap_pyfunction!(provider_readiness, m)?)?;
    m.add_function(wrap_pyfunction!(provider_model, m)?)?;
    m.add_function(wrap_pyfunction!(provider_default_check, m)?)?;
    m.add_function(wrap_pyfunction!(provider_relink, m)?)?;
    m.add_function(wrap_pyfunction!(provider_edit_options, m)?)?;
    m.add_function(wrap_pyfunction!(provider_catalog, m)?)?;
    m.add_function(wrap_pyfunction!(provider_discovered, m)?)?;
    m.add_function(wrap_pyfunction!(provider_section_card, m)?)?;
    m.add_function(wrap_pyfunction!(provider_summary, m)?)?;
    m.add_function(wrap_pyfunction!(provider_submit_report, m)?)?;
    Ok(())
}
