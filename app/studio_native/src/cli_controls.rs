//! Профиль Studio CLI, краткоживущие разрешения ходов и общий бюджет сообщений канала.
use crate::{
    agent_exchange::cli_delivery,
    agent_json::json_decode,
    cli_session::{cli_bind_profile, cli_probe_result, cli_settings, cli_target_model},
    sqlite::{Db, Obj, apply},
    tool_models::cli_probe_content,
    workspace_actions::{cli_turn_end, cli_turn_open},
};
use pyo3::exceptions::{PyAttributeError, PyPermissionError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PySet, PyString, PyTuple};
type Dict<'py> = Bound<'py, PyDict>;
type Tuple<'py> = Bound<'py, PyTuple>;
type Creation<'py> = (i64, i64, Obj<'py>, Obj<'py>);
type Received<'py> = (i64, Option<(Obj<'py>, &'static str)>);

#[pyfunction]
pub(super) fn cli_admin_view<'py>(
    db: &Obj<'py>,
    defaults: &Obj<'py>,
    decrypt: &Obj<'py>,
    invalid: &Obj<'py>,
    vision: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let row = db.one("SELECT enabled, settings, token_enc FROM studio_cli", ())?;
    if row.is_none() {
        let out = defaults
            .call0()?
            .call_method0("model_dump")?
            .cast_into::<PyDict>()?;
        out.set_item("token_set", false)?;
        return Ok(out);
    }
    let token = row.get_item("token_enc")?;
    let has_token = token.is_truthy()?;
    let reenter = if has_token {
        match decrypt.call1((token,)) {
            Ok(_) => false,
            Err(error) if error.is_instance(db.py(), invalid) => true,
            Err(error) => return Err(error),
        }
    } else {
        false
    };
    cli_settings(
        &row.get_item("settings")?,
        row.get_item("enabled")?.is_truthy()?,
        has_token,
        reenter,
        &vision.call0()?,
    )
}

#[pyfunction]
pub(super) fn cli_save_profile<'py>(
    db: &Obj<'py>,
    config: &Obj<'py>,
    encrypted: &Obj<'py>,
    group_key: &Obj<'py>,
) -> PyResult<bool> {
    let previous = db.one("SELECT settings, token_enc FROM studio_cli", ())?;
    let same = !previous.is_none()
        && json_decode(&previous.get_item(0)?)?
            .get_item("api_url")?
            .eq(config.getattr("api_url")?)?;
    let token = if encrypted.is_none() && same {
        previous.get_item(1)?
    } else {
        encrypted.clone()
    };
    let enabled = config.getattr("enabled")?.is_truthy()?;
    if enabled && !token.is_truthy()? {
        return Ok(false);
    }
    // Прежняя версия Studio при откате читает group_id. Сейчас группу определяет system_key.
    let exclude = PySet::new(db.py(), ["enabled", "vision_model"])?;
    let settings = config.call_method(
        "model_dump_json",
        (),
        Some(&obj!(db.py(),"exclude"=>exclude)),
    )?;
    db.run(
        "INSERT OR REPLACE INTO studio_cli(id, enabled, group_id, settings, token_enc) \
        VALUES(1, ?, (SELECT id FROM access_groups WHERE system_key=?), ?, ?)",
        (enabled, group_key, settings, token),
    )?;
    db.run(
        "INSERT OR REPLACE INTO studio_android(id,vision_model) VALUES(1, ?)",
        (config.getattr("vision_model")?,),
    )?;
    db.run("DELETE FROM studio_android_checks", ())?;
    if !enabled || !same {
        db.run("DELETE FROM studio_cli_turns", ())?;
    }
    Ok(true)
}

#[pyfunction]
pub(super) fn cli_access(
    db: &Obj<'_>,
    uid: i64,
    owner: i64,
    group_key: &Obj<'_>,
) -> PyResult<bool> {
    let count = db.one(
        "SELECT count(*) FROM users u WHERE u.id IN (?,?) AND NOT u.disabled \
         AND EXISTS (SELECT 1 FROM studio_cli WHERE enabled=1) \
         AND (u.is_admin OR EXISTS (SELECT 1 FROM access_groups g JOIN access_group_members m ON m.group_id=g.id \
         WHERE g.system_key=? AND m.user_id=u.id))", (uid,owner,group_key))?.get_item(0)?;
    count.eq(if uid == owner { 1 } else { 2 })
}

#[pyfunction]
pub(super) fn cli_configure_turn<'py>(
    db: &Obj<'py>,
    args: &Dict<'py>,
    data: &Obj<'py>,
    catalog: (Dict<'py>, Tuple<'py>),
    android: bool,
    vision: &Obj<'py>,
    creation: Option<Creation<'py>>,
) -> PyResult<()> {
    cli_bind_profile(args, data, &catalog.0, &catalog.1, android, vision)?;
    if let Some((uid, aid, token, now)) = creation {
        let turn = token.call1((16,))?;
        let writes = cli_turn_open(uid, aid, args, turn.extract()?, now.call0()?.extract()?)?;
        apply(db, writes)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn cli_close_turn<'py>(
    db: &Obj<'py>,
    aid: i64,
    turn: &Obj<'py>,
    completed: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<()> {
    apply(db, cli_turn_end(aid, turn, completed, now)?)
}

#[pyfunction]
pub(super) fn cli_active_turn<'py>(
    db: &Obj<'py>,
    link: &Obj<'py>,
    turn: &Obj<'py>,
    now: f64,
    available: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let row = db.one(
        "SELECT t.user_id, t.project, c.settings, c.token_enc FROM studio_cli_turns t \
         JOIN agents a ON a.id=t.agent_id JOIN users u ON u.id=a.user_id JOIN studio_cli c ON c.enabled=1 \
         WHERE t.agent_id=? AND t.turn=? AND t.created>? AND a.key_hash=? AND NOT u.disabled",
        (link.getattr("agent_id")?,turn,now-86400.0,link.getattr("key_hash")?))?;
    if row.is_none()
        || !available
            .call1((row.get_item("user_id")?, link.getattr("user_id")?))?
            .is_truthy()?
    {
        return Err(PyPermissionError::new_err(()));
    }
    Ok(row)
}

#[pyfunction]
pub(super) fn cli_resolve_model<'py>(
    model: &Obj<'py>,
    link: &Obj<'py>,
    uid: i64,
    purpose: &Obj<'py>,
    vision: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let android = match link.getattr("hello") {
        Ok(hello) => hello.call_method1("get", ("android_v1",))?.is_truthy()?,
        Err(e) if e.is_instance_of::<PyAttributeError>(link.py()) => false,
        Err(e) => return Err(e),
    };
    let owner = link.getattr("user_id")?.eq(uid)?;
    let target = if android && owner && purpose.eq("vision")? {
        vision.call0()?
    } else {
        link.py().None().into_bound(link.py())
    };
    cli_target_model(model, android, owner, purpose, &target)
}

#[pyfunction]
pub(super) fn cli_probe_target<'py>(
    db: &Obj<'py>,
    kind: &Obj<'py>,
    parse: &Obj<'py>,
    read_vision: &Obj<'py>,
    gateway: &Obj<'py>,
) -> PyResult<Option<Tuple<'py>>> {
    let py = db.py();
    let row = db.one("SELECT settings, token_enc FROM studio_cli", ())?;
    let config = parse.call1((row.get_item("settings")?,))?;
    let vision = if kind.eq("vision")? {
        let value = read_vision.call0()?;
        if !value.is_truthy()? {
            return Ok(None);
        }
        value
    } else {
        py.None().into_bound(py)
    };
    let model = if vision.is_truthy()? && !vision.eq("main")? {
        vision.clone()
    } else {
        config.getattr("model")?
    };
    if !gateway.call1((config.getattr("api_url")?,))?.is_truthy()? {
        return Ok(None);
    }
    let timeout = (config.getattr("timeout_ms")?.extract::<f64>()? / 1000.0).min(30.0);
    (row, config, vision, model, timeout)
        .into_pyobject(py)
        .map(Some)
}

#[pyfunction]
pub(super) fn cli_check_probe<'py>(
    db: &Obj<'py>,
    response: &Obj<'py>,
    kind: Option<&str>,
    target: &Tuple<'py>,
    read_vision: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let status = response.getattr("status_code")?.extract::<u16>()?;
    let raw = if status == 200 {
        json_decode(&response.getattr("content")?)?
    } else {
        db.py().None().into_bound(db.py())
    };
    let content = cli_probe_content(status, &raw)?;
    let changed = !content.is_instance_of::<PyString>()
        && (db
            .one("SELECT settings, token_enc FROM studio_cli", ())?
            .ne(target.get_item(0)?)?
            || kind == Some("vision") && read_vision.call0()?.ne(target.get_item(2)?)?);
    cli_probe_result(
        &content,
        kind,
        changed,
        &target.get_item(3)?,
        &target.get_item(1)?.getattr("context")?,
    )
}

#[pyfunction]
pub(super) fn cli_relay_close(
    pending: &Dict<'_>,
    discarding: &Dict<'_>,
    replies: &Bound<'_, PySet>,
) -> PyResult<()> {
    for (_, request) in pending {
        request.getattr("task")?.call_method0("cancel")?;
    }
    discarding.clear();
    for task in replies {
        task.call_method0("cancel")?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn cli_relay_finish<'py>(
    relay: &Obj<'py>,
    rid: &Obj<'py>,
    buffered: i64,
) -> PyResult<i64> {
    let request = relay.getattr("pending")?.call_method1("pop", (rid,))?;
    let size = request.getattr("size")?.extract::<i64>()?;
    relay.setattr("size", relay.getattr("size")?.extract::<i64>()? - size)?;
    Ok(buffered - size)
}

#[pyfunction]
pub(super) fn cli_relay_receive<'py>(
    relay: &Obj<'py>,
    frame: &Dict<'py>,
    buffered: i64,
    budget: (i64, i64),
    limits: (usize, usize, usize, usize),
) -> PyResult<Received<'py>> {
    let occupied = relay.getattr("size")?.extract::<i64>()?;
    let free = (budget.0 - occupied).min(budget.1 - buffered);
    let result = cli_delivery(
        frame,
        relay.getattr("pending")?.cast()?,
        relay.getattr("discarding")?.cast()?,
        free,
        limits,
        &relay.getattr("_start")?,
    )?;
    match result {
        Some((_, "accept", size)) => {
            relay.setattr("size", occupied + size as i64)?;
            Ok((buffered + size as i64, None))
        }
        None | Some((_, "cancel", _)) => Ok((buffered, None)),
        Some((rid, action, _)) => Ok((buffered, Some((rid, action)))),
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(cli_admin_view, m)?)?;
    m.add_function(wrap_pyfunction!(cli_save_profile, m)?)?;
    m.add_function(wrap_pyfunction!(cli_access, m)?)?;
    m.add_function(wrap_pyfunction!(cli_configure_turn, m)?)?;
    m.add_function(wrap_pyfunction!(cli_close_turn, m)?)?;
    m.add_function(wrap_pyfunction!(cli_active_turn, m)?)?;
    m.add_function(wrap_pyfunction!(cli_resolve_model, m)?)?;
    m.add_function(wrap_pyfunction!(cli_probe_target, m)?)?;
    m.add_function(wrap_pyfunction!(cli_check_probe, m)?)?;
    m.add_function(wrap_pyfunction!(cli_relay_close, m)?)?;
    m.add_function(wrap_pyfunction!(cli_relay_finish, m)?)?;
    m.add_function(wrap_pyfunction!(cli_relay_receive, m)?)?;
    Ok(())
}
