//! Каталог подключённых устройств, сводка сессий и подготовка действий рабочего места.
use crate::{
    account_changes::cli_device_owners,
    agent_commands::agent_extra_settings,
    agent_dispatch::{software_options, usage_options},
    agent_exchange::{agent_rights, agent_text_valid},
    agent_feed::{activity_devices, activity_sessions, activity_visible, agent_devices},
    agent_files::desktop_operation,
    agent_json::json_decode,
    agent_turns::chat_quota,
    channel::attachment_error,
    desktop_view::desktop_input,
    project_records::{agent_activity_scope, agent_inventory},
    sqlite::Obj,
    turn_wire::turn_limits,
    workspace_requests::{deny, project_ids},
};
use pyo3::exceptions::{PyRecursionError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyList, PySet};

type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Five<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Sessions<'py> = (bool, Dict<'py>, Bound<'py, PySet>);

#[pyfunction]
pub(super) fn device_catalog_view<'py>(
    rows: &List<'py>,
    uid: i64,
    links: &Dict<'py>,
    cli: &Obj<'py>,
    releases: Pair<'py>,
    limits: (Dict<'py>, Dict<'py>),
    engines: Vec<String>,
) -> PyResult<Dict<'py>> {
    let allowed = cli.getattr("allowed")?;
    let studio = if allowed.call1((uid,))?.is_truthy()? {
        cli.call_method0("catalog")?
    } else {
        cli.py().None().into_bound(cli.py())
    };
    let owners = cli_device_owners(rows.as_any(), links, &studio, &allowed)?;
    agent_devices(
        rows,
        links,
        uid,
        &owners,
        &studio,
        &releases.0,
        &releases.1,
        &limits.0,
        &limits.1,
        engines,
    )
}

#[pyfunction]
pub(super) fn device_activity_sources<'py>(
    db: &Obj<'py>,
    uid: i64,
    links: &Dict<'py>,
    expire: &Obj<'py>,
) -> PyResult<List<'py>> {
    expire.call0()?;
    let rows = agent_inventory(db, uid, false)?;
    activity_devices(rows.cast()?, links)
}

fn shared_agent<'py>(access: &Obj<'py>, uid: i64, aid: i64) -> PyResult<Obj<'py>> {
    access.call_method("agent", (uid, aid), Some(&obj!(access.py(),"shared"=>true)))
}

#[pyfunction]
pub(super) fn device_activity_read<'py>(
    db: &Obj<'py>,
    uid: i64,
    aid: i64,
    data: &Obj<'py>,
    bridge: &Obj<'py>,
    access: &Obj<'py>,
    available: &Obj<'py>,
) -> PyResult<Sessions<'py>> {
    let agent = shared_agent(access, uid, aid)?;
    let owner = agent.get_item("user_id")?;
    let shared = owner.ne(uid)?;
    let allowed = if shared {
        Some(access.call_method1("projects", (uid, aid))?.extract()?)
    } else {
        None
    };
    let studio = available.call1((uid, owner))?.is_truthy()?;
    let (unread, hidden) = agent_activity_scope(db, aid, uid, allowed, studio)?;
    let link = bridge.getattr("LINKS")?.call_method1("get", (aid,))?;
    let hello = if link.is_truthy()? {
        link.getattr("hello")?
    } else {
        PyDict::new(db.py()).into_any()
    };
    let (items, projects) = activity_sessions(
        data,
        &hello,
        &bridge.getattr("DEEPSEEK_MODEL_ID")?,
        &bridge.getattr("OPENCODE_MODEL_ID")?,
        &unread,
        &hidden,
    )?;
    Ok((shared, items, projects))
}

#[pyfunction]
pub(super) fn device_activity_finish<'py>(
    items: &Dict<'py>,
    uid: i64,
    aid: i64,
    shared: bool,
    access: &Obj<'py>,
) -> PyResult<List<'py>> {
    let allowed = if shared {
        shared_agent(access, uid, aid)?;
        Some(access.call_method1("projects", (uid, aid))?.extract()?)
    } else {
        None
    };
    activity_visible(items, allowed)
}

#[pyfunction]
pub(super) fn device_usage_request<'py>(
    link: &Obj<'py>,
    aid: i64,
    engine: &str,
    model: &Obj<'py>,
    catalog: (Dict<'py>, Dict<'py>),
    require: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let hello = if link.is_none() {
        link.clone()
    } else {
        link.getattr("hello")?
    };
    let extra = usage_options(&hello, engine, model, &catalog.0, &catalog.1)?;
    if engine != "claude" {
        require.call1((aid, engine))?;
    }
    Ok(extra)
}

#[pyfunction]
pub(super) fn device_reset_usage<'py>(
    request: &Obj<'py>,
    aid: i64,
    body: &Obj<'py>,
    links: &Dict<'py>,
    code: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    code.call_method1("own_agent", (request, aid))?;
    let engine = body.getattr("engine")?;
    if engine.eq("codex")? {
        code.call_method1("require_engine", (aid, &engine))?;
    }
    let flag = if engine.eq("claude")? {
        "claude_usage_reset"
    } else {
        "usage_reset"
    };
    if let Some(link) = links.get_item(aid)?.filter(|v| !v.is_none()) {
        if !link
            .getattr("hello")?
            .call_method1("get", (flag,))?
            .is_truthy()?
        {
            return deny(
                &code.getattr("_refuse")?,
                409,
                "unsupported",
                "обновите мост для сброса лимита",
            );
        }
    }
    Ok(obj!(code.py(),"engine"=>engine,"idempotency_key"=>body.getattr("idempotency_key")?.str()?))
}

#[pyfunction]
pub(super) fn device_desktop_request<'py>(
    request: &Obj<'py>,
    aid: i64,
    op: &str,
    values: &Dict<'py>,
    checks: Pair<'py>,
) -> PyResult<String> {
    let agent = checks.0.call1((request, aid))?;
    checks.1.call1((aid, "desktop"))?;
    desktop_operation(op, values, agent.get_item("platform")?.eq("android")?)
}

#[pyfunction]
pub(super) fn device_desktop_input<'py>(
    request: &Obj<'py>,
    aid: i64,
    body: &Obj<'py>,
    checks: Triple<'py>,
) -> PyResult<Obj<'py>> {
    let (lookup, require, refuse) = checks;
    let android = lookup
        .call1((request, aid))?
        .get_item("platform")?
        .eq("android")?;
    if android {
        require.call1((aid, "desktop_touch"))?;
    }
    let data = body.call_method(
        "model_dump",
        (),
        Some(&obj!(request.py(),"exclude_none"=>true)),
    )?;
    if !desktop_input(&data, android)? {
        let message = if android {
            "Нужны один жест и версия кадра"
        } else {
            "Жесты доступны только на телефоне"
        };
        return deny(&refuse, 422, "invalid", message);
    }
    Ok(data)
}

#[pyfunction]
pub(super) fn device_software_request<'py>(
    aid: i64,
    tool: &str,
    installation: &Obj<'py>,
    catalog: Pair<'py>,
    require: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let (required, selector) = software_options(tool, installation, &catalog.0, &catalog.1)?;
    if let Some(flag) = required {
        require.call1((aid, flag))?;
    }
    Ok(selector)
}

#[pyfunction]
pub(super) fn device_cli_install<'py>(
    request: &Obj<'py>,
    aid: i64,
    links: &Dict<'py>,
    checks: Triple<'py>,
) -> PyResult<()> {
    let (owner, require, refuse) = checks;
    if owner
        .call1((request, aid))?
        .get_item("platform")?
        .eq("android")?
    {
        return deny(
            &refuse,
            409,
            "unsupported",
            "На Android Studio CLI встроен в мост",
        );
    }
    require.call1((request.getattr("state")?.getattr("user")?.getattr("id")?,))?;
    if let Some(link) = links.get_item(aid)? {
        if link.is_truthy()? && !link.getattr("hello")?.contains("studio_install")? {
            return deny(
                &refuse,
                409,
                "unsupported",
                "Обновите мост для установки Studio CLI",
            );
        }
    }
    Ok(())
}

#[pyfunction]
pub(super) fn device_chat_start<'py>(
    request: &Obj<'py>,
    aid: i64,
    pid: &Obj<'py>,
    chat: &Obj<'py>,
    checks: Five<'py>,
) -> PyResult<Obj<'py>> {
    let (operations, lookup, editable, refuse, require) = checks;
    operations.call1((request.getattr("state")?.getattr("user")?.getattr("id")?,))?;
    let agent = lookup.call1((request, aid))?;
    operations.call1((agent.get_item("user_id")?,))?;
    project_ids(pid, chat, &refuse)?;
    editable.call1((request, aid, pid))?;
    if !chat.is_none() {
        require.call1((aid, "chat_fork"))?;
    }
    Ok(agent)
}

#[pyfunction]
pub(super) fn device_new_engine<'py>(
    request: &Obj<'py>,
    aid: i64,
    links: &Dict<'py>,
    checks: Triple<'py>,
) -> PyResult<Obj<'py>> {
    let (choose, require, refuse) = checks;
    let engine = choose.call1((request, aid))?;
    if engine.ne("claude")? {
        require.call1((aid, &engine))?;
    } else if let Some(link) = links.get_item(aid)?.filter(|v| !v.is_none()) {
        if link
            .getattr("hello")?
            .call_method1("get", ("claude_installed",))?
            .is(PyBool::new(links.py(), false))
        {
            return deny(
                &refuse,
                409,
                "unsupported",
                "Установите Claude Code на компьютере",
            );
        }
    }
    Ok(engine)
}

#[pyfunction]
pub(super) fn device_chat_branch<'py>(
    request: &Obj<'py>,
    aid: i64,
    chat: &Obj<'py>,
    features: &Obj<'py>,
    fork: &Obj<'py>,
    checks: Five<'py>,
) -> PyResult<Obj<'py>> {
    let (require, engine, owner, feature, refuse) = checks;
    if fork.is_none() {
        require.call1((aid, "subagents"))?;
    }
    let selected = engine.call1((request, aid, chat))?;
    if fork.is_none() && selected.eq("antigravity")? {
        owner.call1((request, aid))?;
        feature.call1((aid, &selected, "subagents"))?;
    } else if !fork.is_none() && features.contains(&selected)? {
        let action = if fork.getattr("message_id")?.is_truthy()? {
            "fork_point"
        } else {
            "fork"
        };
        feature.call1((aid, &selected, action))?;
    } else {
        match selected.extract::<&str>()? {
            "deepseek" | "antigravity" | "pi" => {
                return deny(
                    &refuse,
                    409,
                    "unsupported",
                    "Список подагентов недоступен у выбранного помощника",
                );
            }
            "opencode" => {
                require.call1((aid, "opencode_features"))?;
            }
            _ => (),
        }
    }
    Ok(selected)
}

#[pyfunction]
pub(super) fn device_fork_slot<'py>(
    recent: &Obj<'py>,
    now: &Obj<'py>,
    maximum: usize,
) -> PyResult<bool> {
    if !chat_quota(recent, now.extract()?, maximum)? {
        return Ok(false);
    }
    recent.call_method1("append", (now,))?;
    Ok(true)
}

fn turn_counts<'py>(link: &Obj<'py>, bridge: &Obj<'py>) -> PyResult<Dict<'py>> {
    let max = bridge.getattr("LIMITS_MAX")?.cast_into::<PyDict>()?;
    if link.is_none() {
        return Ok(max);
    }
    turn_limits(
        &link.getattr("hello")?,
        bridge.getattr("LEGACY_LIMITS")?.cast()?,
        &max,
    )
}

#[pyfunction]
pub(super) fn device_turn_count<'py>(
    link: &Obj<'py>,
    bridge: &Obj<'py>,
    images: &Obj<'py>,
    attachments: &Obj<'py>,
    refuse: &Obj<'py>,
) -> PyResult<()> {
    let counts = turn_counts(link, bridge)?;
    if let Some(message) = attachment_error(counts.as_any(), images.len()?, attachments.len()?)? {
        return deny(refuse, 422, "invalid", &message);
    }
    Ok(())
}

#[pyfunction]
pub(super) fn device_turn_body<'py>(
    raw: &Obj<'py>,
    aid: i64,
    bridge: &Obj<'py>,
    parse: &Obj<'py>,
    limit: usize,
    empty: &str,
    refuse: &Obj<'py>,
) -> PyResult<Pair<'py>> {
    if raw.is_none() {
        return deny(refuse, 413, "too_large", "задание больше предела");
    }
    let parsed = json_decode(raw).and_then(|value| parse.call1((value,)));
    let body = match parsed {
        Err(e)
            if e.is_instance_of::<PyValueError>(raw.py())
                || e.is_instance_of::<PyRecursionError>(raw.py()) =>
        {
            let link = bridge.getattr("LINKS")?.call_method1("get", (aid,))?;
            let counts = turn_counts(&link, bridge)?;
            return deny(
                refuse,
                422,
                "invalid",
                &format!(
                    "нужны текст и до {} вложений",
                    counts.as_any().get_item("attachments")?
                ),
            );
        }
        other => other?,
    };
    if !agent_text_valid(&body, limit)? {
        return deny(refuse, 422, "text", empty);
    }
    let link = bridge.getattr("LINKS")?.call_method1("get", (aid,))?;
    device_turn_count(
        &link,
        bridge,
        &body.getattr("images")?,
        &body.getattr("attachments")?,
        refuse,
    )?;
    Ok((body, link))
}

fn rights<'py>(
    request: Option<&Obj<'py>>,
    aid: i64,
    engine: &Obj<'py>,
    access: &Obj<'py>,
    catalog: &Pair<'py>,
    checks: &Four<'py>,
) -> PyResult<()> {
    let (owner, feature, _, refuse) = checks;
    let (owner_only, required) = match agent_rights(access, engine, &catalog.0, &catalog.1) {
        Err(e) if e.is_instance_of::<PyValueError>(engine.py()) => {
            return deny(refuse, 422, "access", &e.value(engine.py()).to_string());
        }
        other => other?,
    };
    if let Some(request) = request.filter(|_| owner_only) {
        owner.call1((request, aid))?;
    }
    if required {
        feature.call1((aid, engine, "rights"))?;
    }
    Ok(())
}

#[pyfunction]
fn device_chat_options<'py>(
    request: &Obj<'py>,
    aid: i64,
    engine: &Obj<'py>,
    body: &Obj<'py>,
    link: &Obj<'py>,
    catalog: Pair<'py>,
    checks: Four<'py>,
) -> PyResult<Dict<'py>> {
    let (_, feature, capability, refuse) = &checks;
    let access = body.getattr("access")?;
    // В состоянии право владельца уже проверено обработчиком до выбора движка.
    if request.is_none() {
        rights(None, aid, engine, &access, &catalog, &checks)?;
        if !link.is_none()
            && !link
                .getattr("hello")?
                .call_method1("get", ("chat_state",))?
                .is_truthy()?
        {
            return deny(
                refuse,
                409,
                "unsupported",
                "обновите мост для чтения настроек и контекста",
            );
        }
    }
    let settings =
        match agent_extra_settings(link, aid, engine.extract()?, body, feature, capability) {
            Err(e) if e.is_instance_of::<PyValueError>(engine.py()) => {
                return deny(refuse, 422, "invalid", &e.value(engine.py()).to_string());
            }
            other => other?,
        };
    if !request.is_none() {
        rights(Some(request), aid, engine, &access, &catalog, &checks)?;
    }
    Ok(settings)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(device_catalog_view, m)?)?;
    m.add_function(wrap_pyfunction!(device_activity_sources, m)?)?;
    m.add_function(wrap_pyfunction!(device_activity_read, m)?)?;
    m.add_function(wrap_pyfunction!(device_activity_finish, m)?)?;
    m.add_function(wrap_pyfunction!(device_usage_request, m)?)?;
    m.add_function(wrap_pyfunction!(device_reset_usage, m)?)?;
    m.add_function(wrap_pyfunction!(device_desktop_request, m)?)?;
    m.add_function(wrap_pyfunction!(device_desktop_input, m)?)?;
    m.add_function(wrap_pyfunction!(device_software_request, m)?)?;
    m.add_function(wrap_pyfunction!(device_cli_install, m)?)?;
    m.add_function(wrap_pyfunction!(device_chat_start, m)?)?;
    m.add_function(wrap_pyfunction!(device_new_engine, m)?)?;
    m.add_function(wrap_pyfunction!(device_chat_branch, m)?)?;
    m.add_function(wrap_pyfunction!(device_fork_slot, m)?)?;
    m.add_function(wrap_pyfunction!(device_turn_count, m)?)?;
    m.add_function(wrap_pyfunction!(device_turn_body, m)?)?;
    m.add_function(wrap_pyfunction!(device_chat_options, m)?)?;
    Ok(())
}
