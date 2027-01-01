//! Привязка, журнал устройства, замена канала и проверка разрешения Studio CLI.
use crate::{
    account_changes::{agent_installer, agent_key_write, agent_replacement_query},
    agent_exchange::agent_device_name,
    agent_json::default_json,
    cli_controls::{cli_active_turn, cli_configure_turn, cli_resolve_model},
    sqlite::{Db, Obj},
};
use pyo3::exceptions::{PyPermissionError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyTuple};

type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub(super) fn bridge_session_device(db: &Obj<'_>, digest: &str) -> PyResult<String> {
    let row = db.one("SELECT mobile FROM sessions WHERE digest = ?", (digest,))?;
    agent_device_name(&row, digest)
}

#[pyfunction]
pub(super) fn bridge_record_event<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    aid: &Obj<'py>,
    name: &Obj<'py>,
    stamp: &Obj<'py>,
    kind: &Obj<'py>,
    details: (Obj<'py>, Obj<'py>),
) -> PyResult<()> {
    db.run(
        "INSERT INTO agent_events(user_id, agent_id, agent_name, created, kind, device, ip) \
         VALUES (?, ?, ?, ?, ?, ?, ?)",
        (uid, aid, name, stamp, kind, details.0, details.1),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn bridge_connect<'py>(
    links: &Dict<'py>,
    link: &Obj<'py>,
    row: &Obj<'py>,
    record: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let aid = link.getattr("agent_id")?;
    let name = row.get_item("name")?;
    link.setattr("name", &name)?;
    let previous = links.get_item(&aid)?;
    links.set_item(&aid, link)?;
    record.call(
        (link.getattr("user_id")?, aid, name, "online"),
        Some(&obj!(link.py(), "ip"=>link.getattr("ip")?)),
    )?;
    Ok(previous)
}

#[pyfunction]
fn bridge_user_links<'py>(links: &Dict<'py>, uid: &Obj<'py>) -> PyResult<Vec<Obj<'py>>> {
    let mut matched = Vec::new();
    for (_, link) in links.iter() {
        if link.getattr("user_id")?.eq(uid)? {
            matched.push(link);
        }
    }
    Ok(matched)
}

#[pyfunction]
pub(super) fn bridge_email_codes<'py>(db: &Obj<'py>, uid: &Obj<'py>) -> PyResult<bool> {
    db.one("SELECT email_codes FROM users WHERE id=?", (uid,))?
        .get_item(0)?
        .is_truthy()
}

#[pyfunction]
pub(super) fn bridge_rotate_key<'py>(
    db: &Obj<'py>,
    uid: i64,
    device: &Obj<'py>,
    next_hash: &Obj<'py>,
    links: &Dict<'py>,
) -> PyResult<&'static str> {
    if links.contains(device.get_item("id")?)? {
        return Ok("device_online");
    }
    let (sql, args) = agent_key_write(uid, device, next_hash)?;
    Ok(if db.one(sql, args)?.is_none() {
        "changed"
    } else {
        "rotated"
    })
}

#[pyfunction]
pub(super) fn bridge_enroll_device<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    name: &Obj<'py>,
    security: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let key = security.call_method0("new_token")?;
    let digest = security.call_method1("digest", (&key,))?;
    let id = db
        .run(
            "INSERT INTO agents(user_id, name, key_hash, created) VALUES (?, ?, ?, ?)",
            (uid, name, digest, now.call0()?),
        )?
        .getattr("lastrowid")?;
    Ok((id, key))
}

#[pyfunction]
pub(super) fn bridge_revoke_device<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    aid: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "DELETE FROM agents WHERE id = ? AND user_id = ? RETURNING name",
        (aid, uid),
    )
}

#[pyfunction]
pub(super) fn bridge_replacement_losses<'py>(
    db: &Obj<'py>,
    aid: i64,
    now: f64,
) -> PyResult<Obj<'py>> {
    let (sql, args) = agent_replacement_query(aid, now);
    db.py()
        .import("builtins")?
        .getattr("dict")?
        .call1((db.one(sql, args)?,))
}

#[pyfunction]
pub(super) fn bridge_install_command<'py>(
    digest: &Obj<'py>,
    issued: &Obj<'py>,
    origin: &str,
    path: &str,
    encrypt: &Obj<'py>,
    quote: &Obj<'py>,
) -> PyResult<String> {
    let fields = PyList::empty(digest.py());
    fields.append("linux-install")?;
    fields.append(digest)?;
    fields.append(issued)?;
    let ticket = encrypt
        .call1((default_json(fields.as_any())?,))?
        .call_method1("decode", ("ascii",))?;
    let url = quote.call1((format!("{}{path}", origin.trim_end_matches('/')),))?;
    Ok(format!(
        "(f=$(mktemp) && trap 'rm -f -- \"$f\"' EXIT && printf '%s\\n' 'Authorization: Bearer {ticket}' | curl -fsS -H @- -o \"$f\" {url} && sh \"$f\")"
    ))
}

#[pyfunction]
pub(super) fn bridge_validate_install<'py>(
    db: &Obj<'py>,
    header: &str,
    now: f64,
    lifetime: f64,
    decrypt: &Obj<'py>,
    email: &Obj<'py>,
    locked: &Obj<'py>,
) -> PyResult<()> {
    let digest = agent_installer(header, now, lifetime, decrypt)?;
    let row = db.one(
        "SELECT s.user_id FROM sessions s JOIN users u ON u.id=s.user_id \
                   WHERE s.digest=? AND s.expires>? AND u.disabled=0",
        (&digest, now),
    )?;
    if row.is_none()
        || !email.call1((row.get_item("user_id")?,))?.is_truthy()?
        || locked.call1((digest, "code"))?.is_truthy()?
    {
        return Err(PyValueError::new_err(()));
    }
    Ok(())
}

#[pyfunction]
pub(super) fn cli_vision_setting<'py>(db: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    let row = db.one("SELECT vision_model FROM studio_android WHERE id=1", ())?;
    if row.is_truthy()? {
        Ok(Some(row.get_item(0)?))
    } else {
        Ok(None)
    }
}

#[pyfunction]
pub(super) fn cli_authorize_request<'py>(
    db: &Obj<'py>,
    link: &Obj<'py>,
    turn: &Obj<'py>,
    purpose: &Obj<'py>,
    now: f64,
    cli: &Obj<'py>,
    projects: &Obj<'py>,
) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let row = cli_active_turn(db, link, turn, now, &cli.getattr("available")?)?;
    let uid = row.get_item("user_id")?;
    let key = (&uid, link.getattr("agent_id")?, row.get_item("project")?).into_pyobject(db.py())?;
    projects.call_method1("agent", &key)?;
    if projects.call_method1("role", key)?.eq("viewer")? {
        return Err(PyPermissionError::new_err(()));
    }
    let config = cli
        .getattr("Config")?
        .call_method1("model_validate_json", (row.get_item("settings")?,))?;
    if !cli
        .call_method1("gateway", (config.getattr("api_url")?,))?
        .is_truthy()?
    {
        return Err(PyPermissionError::new_err(()));
    }
    let model = cli_resolve_model(
        &config.getattr("model")?,
        link,
        uid.extract()?,
        purpose,
        &cli.getattr("vision")?,
    )?;
    config.setattr("model", model)?;
    Ok((config, row.get_item("token_enc")?))
}

type CliCallbacks<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
#[pyfunction]
pub(super) fn cli_prepare_turn<'py>(
    db: &Obj<'py>,
    args: &Dict<'py>,
    settings: &Dict<'py>,
    catalog: (Dict<'py>, Bound<'py, PyTuple>),
    android: bool,
    creation: Option<(i64, i64, Obj<'py>, Obj<'py>)>,
    callbacks: CliCallbacks<'py>,
) -> PyResult<()> {
    let (parse, gateway, error) = callbacks;
    let py = db.py();
    let vision = settings.call_method1("pop", ("vision_model",))?;
    settings.del_item("token_set")?;
    let conflict = |message: &str| -> PyResult<()> {
        let detail = obj!(py, "code"=>"studio_cli", "message"=>message);
        Err(PyErr::from_value(error.call1((409, detail))?))
    };
    if settings
        .call_method1("pop", ("reenter", false))?
        .is_truthy()?
    {
        return conflict("Введите ключ Studio CLI заново");
    }
    let config = parse.call((), Some(settings))?;
    if !gateway.call1((config.getattr("api_url")?,))?.is_truthy()? {
        return conflict("Шлюз Studio CLI недоступен по правилам сервера");
    }
    let kwargs = obj!(py,"exclude"=>PySet::new(py,["api_url"])?);
    let data = config.call_method("model_dump", (), Some(&kwargs))?;
    cli_configure_turn(db, args, &data, catalog, android, &vision, creation)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(bridge_session_device, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_record_event, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_connect, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_user_links, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_email_codes, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_rotate_key, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_enroll_device, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_revoke_device, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_replacement_losses, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_install_command, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_validate_install, m)?)?;
    m.add_function(wrap_pyfunction!(cli_vision_setting, m)?)?;
    m.add_function(wrap_pyfunction!(cli_authorize_request, m)?)?;
    m.add_function(wrap_pyfunction!(cli_prepare_turn, m)?)?;
    Ok(())
}
