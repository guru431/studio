//! Профиль, обработка ответов провайдера и паспорта подключений. Сеть и доступ остаются у сервера.
use crate::{
    agent_json::json_decode,
    diagnostics::{browser_check, probe_discovery, probe_layers, probe_model_ids, probe_result},
    gateway::{cleaner_layers, gateway_words, key_state, route_outcome},
    gateway_settings::profile_write,
    generation::profile_params,
    models::{configured_models, passport_entries},
    probes::{passport_probe, passport_view},
    providers::{profile_view, saved_params},
    sqlite::{Db, Obj},
};
use pyo3::exceptions::{PyRecursionError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyList, PySlice, PyString};
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
pub(super) type ModelRules = (usize, Vec<String>, Vec<(Vec<String>, Vec<String>)>, usize);
type Callbacks<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
pub(super) fn provider_profile_document<'py>(
    db: &Obj<'py>,
    conn: &Obj<'py>,
    body: &Obj<'py>,
    now: &Obj<'py>,
    provider: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let cid = conn.getattr("id")?;
    if !body.is_none() {
        let options = obj!(db.py(),"exclude_none"=>true);
        let data = body.call_method("model_dump", (), Some(&options))?;
        let (sql, args) = profile_write(&cid, &data, now)?;
        db.run(sql, args)?;
    }
    let row = db.one(
        "SELECT system_text, params, suggestions, model_params FROM connection_profiles \
        WHERE connection_id = ?",
        (cid,),
    )?;
    profile_view(&row, &provider.call1((conn,))?)
}

#[pyfunction]
fn provider_profile_field<'py>(db: &Obj<'py>, conn: &Obj<'py>, field: &str) -> PyResult<Obj<'py>> {
    let py = db.py();
    let column = match field {
        "exists" => "1",
        "system_text" => "system_text",
        "suggestions" => "suggestions",
        _ => return Err(PyValueError::new_err("field")),
    };
    let row = if conn.getattr("cleaner")?.is_truthy()? {
        py.None().into_bound(py)
    } else {
        db.one(
            &format!("SELECT {column} FROM connection_profiles WHERE connection_id = ?"),
            (conn.getattr("id")?,),
        )?
    };
    match (field, row.is_none()) {
        ("exists", missing) => Ok(PyBool::new(py, !missing).to_owned().into_any()),
        ("system_text", true) => Ok(PyString::new(py, "").into_any()),
        ("system_text", false) => row.get_item(0),
        (_, true) => Ok(PyList::empty(py).into_any()),
        (_, false) => json_decode(&row.get_item(0)?),
    }
}

#[pyfunction]
fn provider_profile_options<'py>(
    db: &Obj<'py>,
    conn: &Obj<'py>,
    model: &Obj<'py>,
    provider: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    if conn.getattr("cleaner")?.is_truthy()? {
        return Ok(PyDict::new(db.py()));
    }
    let row = db.one(
        "SELECT params, model_params FROM connection_profiles WHERE connection_id = ?",
        (conn.getattr("id")?,),
    )?;
    let saved = saved_params(&row, model)?;
    if saved.is_empty() || provider.is_none() {
        return Ok(saved);
    }
    profile_params(&saved, provider.call1((conn,))?.extract()?)
}

#[pyfunction]
fn gateway_response_object<'py>(response: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = response.py();
    match response
        .getattr("content")
        .and_then(|raw| json_decode(&raw))
    {
        Ok(body) => Ok(body
            .cast_into::<PyDict>()
            .unwrap_or_else(|_| PyDict::new(py))),
        Err(e)
            if e.is_instance_of::<PyValueError>(py) || e.is_instance_of::<PyRecursionError>(py) =>
        {
            Ok(PyDict::new(py))
        }
        Err(e) => Err(e),
    }
}

#[pyfunction]
pub(super) fn gateway_response_words<'py>(
    response: &Obj<'py>,
    conn: &Obj<'py>,
    key_place: &str,
    down: &str,
) -> PyResult<String> {
    let code = response.getattr("status_code")?.extract::<i32>()?;
    let hidden = conn.getattr("shared")?.is_truthy()? && !conn.getattr("user_id")?.is_none();
    // Отказ в ключе и скрытые подробности общего подключения не требуют чтения тела.
    let body = if code == 401 || (hidden && !matches!(code, 429 | 503)) {
        PyDict::new(response.py())
    } else {
        gateway_response_object(response)?
    };
    gateway_words(code, &body, conn, key_place, down)
}

#[pyfunction]
pub(super) fn provider_key_state<'py>(
    response: &Obj<'py>,
    labels: &Dict<'py>,
    limit: usize,
    cleaner: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = response.py();
    let code = response.getattr("status_code")?.extract::<i32>()?;
    if !cleaner.is_none() && !cleaner.call_method1("refusal", (response,))?.is_none() && code != 200
    {
        let words = cleaner
            .call_method1("words", (response,))?
            .get_item(PySlice::new(py, 0, limit as isize, 1))?;
        return Ok(obj!(py,"state"=>"unknown","code"=>code,"words"=>words));
    }
    let body = if matches!(code, 200 | 401 | 403) {
        PyDict::new(py)
    } else {
        gateway_response_object(response)?
    };
    key_state(code, &body, labels, limit)
}

#[pyfunction]
pub(super) fn provider_layers<'py>(
    row: &Dict<'py>,
    response: &Obj<'py>,
    words: &Obj<'py>,
    limit: isize,
) -> PyResult<()> {
    if response.is_none() {
        return Ok(());
    }
    let detail = if response.getattr("status_code")?.eq(200)? {
        let body = gateway_response_object(response)?;
        cleaner_layers(&body)?.filter(|s| !s.is_empty())
    } else {
        Some(
            words
                .call1((response,))?
                .get_item(PySlice::new(row.py(), 0, limit, 1))?
                .extract()?,
        )
    };
    probe_layers(row, detail.as_deref())
}

#[pyfunction]
pub(super) fn provider_listing<'py>(
    row: &Dict<'py>,
    response: &Obj<'py>,
    rules: ModelRules,
) -> PyResult<Option<List<'py>>> {
    if response.is_none() || response.getattr("status_code")?.ne(200)? {
        return Ok(None);
    }
    let raw = gateway_response_object(response)?.call_method1("get", ("data",))?;
    let entries = passport_entries(&raw, rules.0, rules.1, rules.2, rules.3)?;
    row.set_item("count", entries.len())?;
    Ok(Some(entries))
}

#[pyfunction]
fn provider_sections<'py>(
    conn: &Obj<'py>,
    slots: &Obj<'py>,
    listed: &Obj<'py>,
    sections: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let links = sections.call_method1(
        "sections_of",
        (conn.getattr("user_id")?, conn.getattr("id")?),
    )?;
    let models = probe_discovery(
        links.extract()?,
        conn.getattr("kind")?.eq("srvllm")?,
        slots,
        listed,
    )?;
    let result = PyDict::new(conn.py());
    for (section, ids) in models.iter() {
        result.set_item(
            &section,
            sections.call_method1("discovered", (conn, &section, ids))?,
        )?;
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn provider_check_report<'py>(
    conn: &Obj<'py>,
    snap: &Obj<'py>,
    routes: &List<'py>,
    listed: Option<&List<'py>>,
    slots: &Obj<'py>,
    maximum: usize,
    callbacks: Callbacks<'py>,
) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let py = conn.py();
    let (passport, probes, found) = callbacks;
    let ids = probe_model_ids(listed)?;
    let empty = PyList::empty(py);
    let entries = configured_models(
        py,
        conn.getattr("model_options")?.cast()?,
        listed.unwrap_or(&empty),
        slots.extract()?,
        maximum,
    )?;
    // Пробы могли обновиться за время ожидания. Читаем их перед сохранением свежего паспорта.
    let built = passport.call1((conn, "server", routes, entries, probes.call1((snap,))?))?;
    Ok((built, found.call1((conn, slots, ids))?))
}

#[pyfunction]
pub(super) fn provider_probe_answer<'py>(
    response: &Obj<'py>,
    conn: &Obj<'py>,
    params: &Dict<'py>,
    ms: u64,
    limit: usize,
    callbacks: Callbacks<'py>,
) -> PyResult<Dict<'py>> {
    let (cleaner, refusal, other) = callbacks;
    let code = response.getattr("status_code")?.extract::<u16>()?;
    let py = response.py();
    if code == 200 {
        return probe_result(py, code, ms, "", limit);
    }
    let own = if conn.getattr("routed")?.is_truthy()? {
        cleaner.call_method1("refusal", (response,))?
    } else {
        py.None().into_bound(py)
    };
    let reason = if !own.is_none() {
        if code == 404 && own.get_item(0)?.eq("chat")? {
            cleaner.call_method1("forget", (conn, "probe", conn.getattr("id")?.str()?))?;
        }
        cleaner.call_method1("words", (response,))?
    } else if code == 400 {
        let issue = refusal.call1((response.getattr("text")?, params))?;
        if issue.is_truthy()? {
            issue
        } else {
            other.call1((response,))?
        }
    } else {
        other.call1((response,))?
    };
    probe_result(py, code, ms, reason.extract()?, limit)
}

#[pyfunction]
pub(super) fn provider_browser_report<'py>(
    conn: &Obj<'py>,
    body: &Obj<'py>,
    previous: Option<&Dict<'py>>,
    fresh: &Dict<'py>,
    rules: ModelRules,
    hooks: Callbacks<'py>,
) -> PyResult<(Dict<'py>, Obj<'py>, &'static str)> {
    let py = body.py();
    let (now, profile, found_of) = hooks;
    let raw_routes = body.getattr("routes")?;
    let raw_models = body.getattr("models")?;
    let mut found = PyDict::new(py).into_any();
    if raw_routes.is_none() && raw_models.is_none() {
        let built = passport_probe(
            previous,
            "browser",
            profile.call1((conn,))?.extract()?,
            fresh,
        )?;
        return Ok((built, found, "пробный-ответ"));
    }
    let probes = if let Some(base) = previous {
        match base.get_item("probes")? {
            Some(data) if data.is_truthy()? => data.cast::<PyDict>()?.copy()?,
            _ => PyDict::new(py),
        }
    } else {
        PyDict::new(py)
    };
    probes.update(fresh.as_mapping())?;
    let models = raw_models.extract::<Option<List<'_>>>()?;
    let routes = raw_routes.extract::<Option<List<'_>>>()?;
    let (models, routes) = browser_check(py, models.as_ref(), routes.as_ref())?;
    let listed = passport_entries(&models, rules.0, rules.1, rules.2, rules.3)?;
    let entries = configured_models(
        py,
        conn.getattr("model_options")?.cast()?,
        &listed,
        None,
        rules.3,
    )?;
    let built = passport_view(
        &now.call0()?,
        "browser",
        profile.call1((conn,))?.extract()?,
        &routes,
        &entries,
        &probes,
    )?;
    if !raw_models.is_none() {
        found = found_of.call1((conn, py.None(), probe_model_ids(Some(&listed))?))?;
    }
    let outcome = if raw_routes.is_none() {
        "модели"
    } else {
        route_outcome(&routes)?
    };
    Ok((built, found, outcome))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(provider_profile_document, m)?)?;
    m.add_function(wrap_pyfunction!(provider_profile_field, m)?)?;
    m.add_function(wrap_pyfunction!(provider_profile_options, m)?)?;
    m.add_function(wrap_pyfunction!(gateway_response_object, m)?)?;
    m.add_function(wrap_pyfunction!(gateway_response_words, m)?)?;
    m.add_function(wrap_pyfunction!(provider_key_state, m)?)?;
    m.add_function(wrap_pyfunction!(provider_layers, m)?)?;
    m.add_function(wrap_pyfunction!(provider_listing, m)?)?;
    m.add_function(wrap_pyfunction!(provider_sections, m)?)?;
    m.add_function(wrap_pyfunction!(provider_check_report, m)?)?;
    m.add_function(wrap_pyfunction!(provider_probe_answer, m)?)?;
    m.add_function(wrap_pyfunction!(provider_browser_report, m)?)?;
    Ok(())
}
