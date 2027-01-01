//! Подключения моделей. Адрес, маршрут Cleaner и получатель ключа проверяются
//! по текущей строке, включая операции над ранее сохранённым снимком.
use super::{Dict, List, Obj, db};
use crate::connection_state::connection_recipient;
use crate::models::{context_size, model_items};
use crate::owner_lists::{provider_get, provider_list};
use crate::provider_cards::{
    provider_admin, provider_card, provider_passport, provider_passport_at, provider_set_passport,
    provider_snapshot,
};
use crate::provider_changes::{
    provider_change_connection, provider_create_connection, provider_delete_connection,
};
use crate::provider_limits::{
    provider_address, provider_browser_allowed, provider_destination_current,
    provider_model_access, provider_requested_count, provider_secret_for_request,
};
use crate::provider_policy::{provider_direct_token, provider_dropped, provider_endpoint};
use crate::provider_validation::{
    provider_filter, provider_route_record, provider_section_request,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};

type Tuple<'py> = Bound<'py, PyTuple>;
type Three<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Checks<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

pub(super) fn validated<T>(app: &Bound<'_, PyModule>, result: PyResult<T>) -> PyResult<T> {
    let py = app.py();
    match result {
        Err(err) if err.is_instance_of::<PyValueError>(py) => {
            let args = err.value(py).getattr("args")?.cast_into::<PyTuple>()?;
            Err(PyErr::from_value(app.call_method1("_bad", args)?))
        }
        other => other,
    }
}

#[pyfunction]
fn connection_section_count<'py>(wanted: Obj<'py>) -> PyResult<Obj<'py>> {
    let order = wanted.py().import("sections")?.getattr("SECTIONS")?;
    provider_requested_count(wanted, &order)
}

#[pyfunction]
fn connection_admin_controls(user_id: &Obj<'_>) -> PyResult<bool> {
    Ok(user_id.is_none() || provider_admin(&db(user_id.py())?, user_id)?)
}

#[pyfunction]
fn connection_from_row<'py>(row: &Obj<'py>, user_id: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = row.py();
    let app = py.import("connections")?;
    provider_route_record(
        row,
        user_id,
        &py.import("sections")?.getattr("SECTIONS")?,
        &app.getattr("Connection")?,
        &py.import("upstream")?.getattr("is_allowed")?,
        &py.import("cleaner_route")?.getattr("routes")?,
        &app.getattr("replace")?,
    )
}

#[pyfunction]
fn connection_gate<'py>(user_id: &Obj<'py>, gate: bool) -> PyResult<(String, Tuple<'py>)> {
    provider_filter(
        user_id,
        gate,
        &user_id.py().import("access")?.getattr("shared_filter")?,
    )
}

#[pyfunction]
#[pyo3(signature=(user_id,*,gate=true))]
fn connection_list<'py>(user_id: &Obj<'py>, gate: bool) -> PyResult<List<'py>> {
    let py = user_id.py();
    let app = py.import("connections")?;
    provider_list(
        &db(py)?,
        app.getattr("_COLS")?.extract()?,
        user_id,
        app.call_method1("_gate", (user_id, gate))?.extract()?,
        &app.getattr("_from_row")?,
    )
}

#[pyfunction]
#[pyo3(signature=(user_id, conn_id, *, own=false, gate=true))]
fn connection_get<'py>(
    user_id: &Obj<'py>,
    conn_id: &Obj<'py>,
    own: bool,
    gate: bool,
) -> PyResult<Obj<'py>> {
    let py = user_id.py();
    let app = py.import("connections")?;
    let conn = provider_get(
        &db(py)?,
        app.getattr("_COLS")?.extract()?,
        user_id,
        conn_id,
        own,
        app.call_method1("_gate", (user_id, gate))?.extract()?,
        &app.getattr("_from_row")?,
    )?;
    if conn.is_none() {
        return Err(PyErr::from_value(app.call_method0("_gone")?));
    }
    Ok(conn)
}

#[pyfunction]
fn connection_model_endpoint<'py>(conn: &Obj<'py>) -> PyResult<Tuple<'py>> {
    connection_recipient(conn, &conn.py().None().into_bound(conn.py()))
}

#[pyfunction]
fn connection_still_current(conn: &Obj<'_>) -> PyResult<bool> {
    let app = conn.py().import("connections")?;
    provider_destination_current(conn, &app.getattr("get")?, &app.getattr("HTTPException")?)
}

#[pyfunction]
#[pyo3(signature=(conn,*,route=true))]
fn connection_current_token<'py>(conn: &Obj<'py>, route: bool) -> PyResult<Obj<'py>> {
    let py = conn.py();
    let app = py.import("connections")?;
    let crypto = (
        py.import("security")?.getattr("decrypt")?,
        app.getattr("InvalidToken")?,
    );
    provider_secret_for_request(
        &db(py)?,
        conn,
        &app.getattr("_address")?,
        route,
        py.import("cleaner_route")?.as_any(),
        crypto,
        py.import("upstream")?.as_any(),
    )
}

fn url(conn: &Obj<'_>, path: &str) -> PyResult<String> {
    let base = conn
        .py()
        .import("connections")?
        .call_method1("_api", (conn,))?;
    Ok(format!("{base}{path}"))
}

#[pyfunction]
fn connection_chat_url(conn: &Obj<'_>) -> PyResult<String> {
    url(conn, "/chat/completions")
}

#[pyfunction]
fn connection_models_url(conn: &Obj<'_>) -> PyResult<String> {
    url(conn, "/models")
}

#[pyfunction]
fn connection_slot_url(conn: &Obj<'_>, path: &str) -> PyResult<String> {
    Ok(format!("{}/slot{path}", conn.getattr("base_url")?))
}

#[pyfunction]
fn connection_context_size<'py>(raw: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    let fields = raw
        .py()
        .import("connections")?
        .getattr("CONTEXT_FIELDS")?
        .extract()?;
    Ok(context_size(raw, fields))
}

#[pyfunction]
fn connection_direct_ok(base_url: &Obj<'_>) -> PyResult<bool> {
    let py = base_url.py();
    provider_browser_allowed(
        base_url,
        &py.import("httpx")?.getattr("URL")?,
        &py.import("connections")?.getattr("LOCAL_HOSTS")?,
    )
}

#[pyfunction]
fn connection_dropped(conn: &Obj<'_>) -> PyResult<bool> {
    provider_dropped(
        conn,
        &conn.py().import("connections")?.getattr("_direct_ok")?,
    )
}

#[pyfunction]
fn connection_passport<'py>(conn: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    provider_passport(
        &db(conn.py())?,
        &conn.getattr("id")?,
        &conn.getattr("owner_id")?,
    )
}

#[pyfunction]
fn connection_passport_snapshot<'py>(conn: &Obj<'py>) -> PyResult<Tuple<'py>> {
    provider_snapshot(&db(conn.py())?, conn)
}

#[pyfunction]
fn connection_passport_at<'py>(snap: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    provider_passport_at(&db(snap.py())?, snap)
}

#[pyfunction]
fn connection_save_passport(snap: &Tuple<'_>, passport: &Obj<'_>) -> PyResult<bool> {
    provider_set_passport(&db(snap.py())?, snap, passport)
}

#[pyfunction]
#[pyo3(signature=(conn,passport=true))]
fn connection_card<'py>(conn: &Obj<'py>, passport: bool) -> PyResult<Dict<'py>> {
    let py = conn.py();
    let app = py.import("connections")?;
    let sections = py.import("sections")?;
    let profiles = py.import("profiles")?;
    let cleaner = py.import("cleaner_route")?;
    let view = (
        sections.getattr("SECTIONS")?,
        sections.getattr("accepts")?,
        app.getattr("dropped")?,
        app.getattr("token")?,
        py.import("upstream")?.getattr("UpstreamRefused")?,
    );
    let options = (
        profiles.getattr("is_set")?,
        app.getattr("admin_controls")?,
        profiles.getattr("suggestions_of")?,
        profiles.getattr("effort_ok")?,
        app.getattr("passport_of")?,
    );
    let policy = (
        cleaner.getattr("is_external")?,
        cleaner.getattr("forced")?,
        cleaner.getattr("configured")?,
    );
    provider_card(conn, passport, view, options, policy)
}

#[pyfunction]
fn connection_validate_url(py: Python<'_>, kind: &str, text: &str) -> PyResult<String> {
    let app = py.import("connections")?;
    validated(
        &app,
        provider_endpoint(
            kind,
            text,
            py.import("upstream")?.as_any(),
            app.getattr("PROXIED_PATHS")?.cast()?,
            &app.getattr("LOCAL_HOSTS")?,
        ),
    )
}

#[pyfunction]
#[pyo3(signature=(kind,wanted,s06=false))]
fn connection_validate_sections<'py>(
    kind: &str,
    wanted: &Obj<'py>,
    s06: bool,
) -> PyResult<List<'py>> {
    let py = wanted.py();
    let app = py.import("connections")?;
    validated(
        &app,
        provider_section_request(
            kind,
            wanted,
            s06,
            &app.getattr("KINDS")?,
            &app.getattr("NATIVE_SECTIONS")?,
            py.import("sections")?.getattr("SECTIONS")?.cast()?,
        ),
    )
}

fn checks<'py>(app: &Bound<'py, PyModule>) -> PyResult<Checks<'py>> {
    Ok((
        app.getattr("check_name")?,
        app.getattr("check_token")?,
        app.getattr("check_sections")?,
        app.getattr("check_base_url")?,
        app.getattr("admin_controls")?,
        app.getattr("_bad")?,
    ))
}

fn routes<'py>(app: &Bound<'py, PyModule>) -> PyResult<Four<'py>> {
    let rules = app.getattr("_rules")?;
    Ok((
        rules.getattr("shared")?,
        rules.getattr("gateway")?,
        app.getattr("_check_cleaner")?,
        rules.getattr("routed")?,
    ))
}

fn delivery<'py>(app: &Bound<'py, PyModule>) -> PyResult<Three<'py>> {
    Ok((
        app.getattr("log")?,
        app.getattr("get")?,
        app.getattr("out")?,
    ))
}

#[pyfunction]
fn connection_create<'py>(user_id: &Obj<'py>, body: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = user_id.py();
    let app = py.import("connections")?;
    let hooks = (
        py.import("security")?.getattr("encrypt")?,
        py.import("upstream")?.getattr("is_allowed")?,
        py.import("clock")?.getattr("NOW")?,
        py.import("sections")?.getattr("set_sections")?,
    );
    provider_create_connection(
        &db(py)?,
        user_id,
        body,
        checks(&app)?,
        routes(&app)?,
        hooks,
        delivery(&app)?,
    )
}

#[pyfunction]
fn connection_address<'py>(base_url: &Obj<'py>) -> PyResult<Four<'py>> {
    let py = base_url.py();
    provider_address(
        base_url,
        &py.import("httpx")?.getattr("URL")?,
        &py.import("upstream")?.getattr("DEFAULT_PORTS")?,
    )
}

#[pyfunction]
fn encrypt_checked<'py>(token: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = token.py();
    let checked = py
        .import("connections")?
        .call_method1("check_token", (token,))?;
    py.import("security")?.call_method1("encrypt", (checked,))
}

#[pyfunction]
fn connection_update<'py>(
    user_id: Obj<'py>,
    conn_id: Obj<'py>,
    body: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = user_id.py();
    let app = py.import("connections")?;
    let config = (
        py.import("sections")?.into_any(),
        app.getattr("Connection")?,
    );
    let policy = (
        py.import("upstream")?.getattr("is_allowed")?,
        py.import("cleaner_route")?.into_any(),
        app.getattr("_address")?,
        wrap_pyfunction!(encrypt_checked, py)?.into_any(),
    );
    provider_change_connection(
        &db(py)?,
        (user_id, conn_id),
        body,
        (checks(&app)?, routes(&app)?),
        config,
        policy,
        delivery(&app)?,
    )
}

#[pyfunction]
fn connection_delete(user_id: &Obj<'_>, conn_id: &Obj<'_>) -> PyResult<()> {
    let py = user_id.py();
    let app = py.import("connections")?;
    provider_delete_connection(
        &db(py)?,
        user_id,
        conn_id,
        &app.getattr("get")?,
        &py.import("sections")?.getattr("settle_all")?,
        &app.getattr("log")?,
    )
}

#[pyfunction]
fn connection_require_access(conn: &Obj<'_>) -> PyResult<()> {
    let py = conn.py();
    let app = py.import("connections")?;
    provider_model_access(
        conn,
        &app.getattr("dropped")?,
        &app.getattr("refused")?,
        &py.import("upstream")?.getattr("UpstreamRefused")?,
        &app.getattr("HTTPException")?,
    )
}

#[pyfunction]
fn connection_model_items<'py>(data: &Obj<'py>) -> PyResult<List<'py>> {
    let py = data.py();
    let fields = py
        .import("connections")?
        .getattr("CONTEXT_FIELDS")?
        .extract()?;
    model_items(
        py,
        data,
        fields,
        &py.import("chat_sampling")?.getattr("catalogue")?,
    )
}

#[pyfunction]
fn connection_cards<'py>(user_id: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = user_id.py();
    let app = py.import("connections")?;
    let items = PyList::empty(py);
    for conn in app.call_method1("list_for", (user_id,))?.try_iter()? {
        items.append(app.call_method1("out", (conn?,))?)?;
    }
    Ok(obj!(py,"items"=>items))
}

#[pyfunction]
fn connection_browser_token<'py>(user_id: &Obj<'py>, conn_id: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = user_id.py();
    let app = py.import("connections")?;
    let conn = app.call_method1("get", (user_id, conn_id))?;
    let urls = (app.getattr("chat_url")?, app.getattr("models_url")?);
    match provider_direct_token(
        &conn,
        &app.getattr("_direct_ok")?,
        &app.getattr("token")?,
        urls,
    ) {
        Ok(Some(token)) => Ok(token),
        Ok(None) => {
            let issue = obj!(py, "code"=>"proxied", "message"=>"токен подключения через сервер не выдаётся");
            Err(PyErr::from_value(
                app.call_method1("HTTPException", (403, issue))?,
            ))
        }
        Err(err) if err.matches(py, &py.import("upstream")?.getattr("UpstreamRefused")?)? => Err(
            PyErr::from_value(app.call_method1("refused", (conn, err.value(py)))?),
        ),
        Err(err) => Err(err),
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(connection_section_count, m)?)?;
    m.add_function(wrap_pyfunction!(connection_admin_controls, m)?)?;
    m.add_function(wrap_pyfunction!(connection_from_row, m)?)?;
    m.add_function(wrap_pyfunction!(connection_gate, m)?)?;
    m.add_function(wrap_pyfunction!(connection_list, m)?)?;
    m.add_function(wrap_pyfunction!(connection_get, m)?)?;
    m.add_function(wrap_pyfunction!(connection_model_endpoint, m)?)?;
    m.add_function(wrap_pyfunction!(connection_still_current, m)?)?;
    m.add_function(wrap_pyfunction!(connection_current_token, m)?)?;
    m.add_function(wrap_pyfunction!(connection_chat_url, m)?)?;
    m.add_function(wrap_pyfunction!(connection_models_url, m)?)?;
    m.add_function(wrap_pyfunction!(connection_slot_url, m)?)?;
    m.add_function(wrap_pyfunction!(connection_context_size, m)?)?;
    m.add_function(wrap_pyfunction!(connection_direct_ok, m)?)?;
    m.add_function(wrap_pyfunction!(connection_dropped, m)?)?;
    m.add_function(wrap_pyfunction!(connection_passport, m)?)?;
    m.add_function(wrap_pyfunction!(connection_passport_snapshot, m)?)?;
    m.add_function(wrap_pyfunction!(connection_passport_at, m)?)?;
    m.add_function(wrap_pyfunction!(connection_save_passport, m)?)?;
    m.add_function(wrap_pyfunction!(connection_card, m)?)?;
    m.add_function(wrap_pyfunction!(connection_validate_url, m)?)?;
    m.add_function(wrap_pyfunction!(connection_validate_sections, m)?)?;
    m.add_function(wrap_pyfunction!(connection_create, m)?)?;
    m.add_function(wrap_pyfunction!(connection_address, m)?)?;
    m.add_function(wrap_pyfunction!(connection_update, m)?)?;
    m.add_function(wrap_pyfunction!(connection_delete, m)?)?;
    m.add_function(wrap_pyfunction!(connection_require_access, m)?)?;
    m.add_function(wrap_pyfunction!(connection_model_items, m)?)?;
    m.add_function(wrap_pyfunction!(connection_cards, m)?)?;
    m.add_function(wrap_pyfunction!(connection_browser_token, m)?)
}
