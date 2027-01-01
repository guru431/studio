//! Изменение настроек и прав на панели администратора.
use super::{Dict, db, http, now, reject, uid};
use crate::{
    admin_actions::{
        admin_check_settings, admin_local_user, admin_mcp_access, admin_mcp_policy,
        admin_save_addresses, admin_smtp_edit, admin_storage_probe,
    },
    admin_flow::confirm,
    admin_reports::{admin_connection_list, admin_connection_view, admin_directory, admin_record},
    admin_view::admin_policy,
    async_task::{Task, Value},
    sqlite::Obj,
};
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[pyfunction]
fn admin_update_mail(request: Value, body: Value) -> Task {
    Task::new(move |io| async move {
        let (previous, config, check) = Python::attach(|py| -> PyResult<_> {
            let (before, after, required) =
                admin_smtp_edit(py.import("account_mail")?.as_any(), body.bind(py))?;
            let check = if required {
                Some((
                    uid(request.bind(py))?.extract()?,
                    body.getattr(py, "admin_password")?,
                ))
            } else {
                None
            };
            Ok((before.unbind(), after.unbind(), check))
        })?;
        let required = check.is_some();
        if let Some((id, password)) = check {
            confirm(&io, &request, id, password, "настройка SMTP").await?;
        }
        Python::attach(|py| {
            let mail = py.import("account_mail")?;
            if required {
                let auth = py.import("auth")?;
                admin_check_settings(
                    request.bind(py),
                    previous.bind(py),
                    (auth.getattr("recheck")?, auth.getattr("require_admin")?),
                    &mail.getattr("settings")?,
                    "SMTP",
                    &http(py)?,
                )?;
            }
            mail.call_method1("save_settings", (config, previous))
                .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn admin_directory_settings(request: Value, body: Value, check: bool) -> Task {
    Task::new(move |io| async move {
        let config = io
            .wait(|py| {
                py.import("admin")?.call_method(
                    "_ldap_candidate",
                    (body, &request),
                    Some(&obj!(py, "check"=>check)),
                )
            })
            .await?;
        if check {
            return Python::attach(|py| Ok(obj!(py,"ok"=>true).into_any().unbind()));
        }
        let result = io
            .wait(|py| py.import("ldap_auth")?.call_method1("save", (config,)))
            .await?;
        Python::attach(|py| {
            py.import("admin")?.getattr("log")?.call_method1(
                "info",
                (
                    "администратор %d: сохранены настройки LDAP (enabled=%s)",
                    uid(request.bind(py))?,
                    result.bind(py).get_item("enabled")?,
                ),
            )?;
            Ok(result)
        })
    })
}

#[pyfunction]
fn admin_require_local<'py>(request: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = request.py();
    match admin_local_user(
        &db(py)?,
        request,
        &py.import("auth")?.getattr("require_admin")?,
    )? {
        Some(actor) => Ok(actor),
        None => reject(
            py,
            403,
            "ldap_local_admin",
            "Подключение LDAP настраивает локальный администратор",
        ),
    }
}

#[pyfunction]
fn admin_target<'py>(uid: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = uid.py();
    match admin_record(&db(py)?, uid)? {
        Some(row) => Ok(row),
        None => reject(py, 404, "gone", "такого пользователя нет"),
    }
}

#[pyfunction]
fn admin_exclude_self(admin: &Obj<'_>, uid: &Obj<'_>) -> PyResult<()> {
    if admin.getattr("id")?.eq(uid)? {
        return reject(
            admin.py(),
            409,
            "self",
            "себя отключить, разжаловать и удалить нельзя",
        );
    }
    Ok(())
}

#[pyfunction]
fn admin_list_accounts(py: Python<'_>) -> PyResult<Dict<'_>> {
    let time = now(py)?;
    let busy = py.import("jobs")?.call_method1("active_users", (&time,))?;
    let admin = py.import("admin")?;
    let oidc = py
        .import("state")?
        .getattr("CFG")?
        .getattr("cleaner_oidc")?;
    let items = admin_directory(
        &db(py)?,
        &busy,
        time.extract()?,
        admin.getattr("PRESENT_SEC")?.extract()?,
        admin.getattr("RECENT_SEC")?.extract()?,
        !oidc.is_none(),
    )?;
    Ok(
        obj!(py, "items"=>items, "ldap_configured"=>py.import("ldap_auth")?.call_method0("configured")?),
    )
}

#[pyfunction]
fn admin_remove_account(uid: Value, admin: Value) -> Task {
    Task::new(move |io| async move {
        let count = io
            .wait(|py| {
                admin_exclude_self(admin.bind(py), uid.bind(py))?;
                admin_target(uid.bind(py))?;
                py.import("account")?.call_method(
                    "delete_user_data",
                    (&uid,),
                    Some(&obj!(py, "allow_disabled"=>true)),
                )
            })
            .await?;
        Python::attach(|py| {
            py.import("admin")?.getattr("log")?.call_method1("info",
                ("администратор %d: пользователь %d удалён вместе с историей, файлов в очереди удаления — %d",
                 admin.getattr(py,"id")?,uid,&count))?;
            Ok(obj!(py,"pending_files"=>count).into_any().unbind())
        })
    })
}

#[pyfunction]
fn admin_probe_volume<'py>(media_dir: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = media_dir.py();
    let (result, error) = admin_storage_probe(
        media_dir,
        py.import("manage")?.getattr("BACKUP_GLOB")?.extract()?,
        &py.import("shutil")?.getattr("disk_usage")?,
    )?;
    if let Some(e) = error {
        py.import("admin")?.getattr("log")?.call_method1(
            "warning",
            ("хранилище: список копий базы не прочитан (%s)", e),
        )?;
    }
    Ok(result.into_pyobject(py)?.into_any())
}

#[pyfunction]
fn admin_update_addresses_request<'py>(body: &Obj<'py>, actor: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = body.py();
    let admin = py.import("admin")?;
    let result = admin_save_addresses(
        &db(py)?,
        body,
        py.import("upstream")?.as_any(),
        &admin.getattr("_allowlist_comments")?,
        &http(py)?,
    )?;
    admin.getattr("log")?.call_method1(
        "info",
        (
            "администратор %d: список разрешённых адресов — %d записей",
            actor.getattr("id")?,
            result.as_any().get_item("entries")?.len()?,
        ),
    )?;
    Ok(result)
}

// Общая настройка имеет uid=None. Для личной настройки проверяем существование
// учётки до любого чтения или записи, а событие пишем только после успеха.
fn personal(uid: &Obj<'_>) -> PyResult<bool> {
    if uid.is_none() {
        return Ok(false);
    }
    admin_target(uid)?;
    Ok(true)
}

#[pyfunction]
fn admin_connections_for<'py>(uid: &Obj<'py>) -> PyResult<Dict<'py>> {
    personal(uid)?;
    admin_connection_list(uid.py().import("connections")?.as_any(), uid)
}

#[pyfunction]
fn admin_edit_connection<'py>(
    uid: &Obj<'py>,
    cid: &Obj<'py>,
    body: &Obj<'py>,
    actor: &Obj<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let py = uid.py();
    let log = personal(uid)?;
    let connections = py.import("connections")?;
    let (card, event) = if cid.is_none() {
        (
            Some(connections.call_method1("create", (uid, body))?),
            "администратор %d: пользователю %d добавлено подключение %d",
        )
    } else if body.is_none() {
        connections.call_method1("delete", (uid, cid))?;
        (
            None,
            "администратор %d: у пользователя %d удалено подключение %d",
        )
    } else {
        (
            Some(connections.call_method1("patch", (uid, cid, body))?),
            "администратор %d: у пользователя %d изменено подключение %d",
        )
    };
    let view = card
        .map(|row| admin_connection_view(row.cast()?))
        .transpose()?;
    if log {
        let id = match &view {
            Some(row) if cid.is_none() => row.as_any().get_item("id")?,
            _ => cid.clone(),
        };
        py.import("admin")?
            .getattr("log")?
            .call_method1("info", (event, actor.getattr("id")?, uid, id))?;
    }
    Ok(view)
}

#[pyfunction]
fn admin_sections_for<'py>(uid: &Obj<'py>) -> PyResult<Obj<'py>> {
    personal(uid)?;
    let py = uid.py();
    py.import("sections")?
        .call_method("all_out", (uid,), Some(&obj!(py,"passport"=>false)))
}

#[pyfunction]
fn admin_found_for<'py>(uid: &Obj<'py>, section: &Obj<'py>, cid: &Obj<'py>) -> PyResult<Obj<'py>> {
    personal(uid)?;
    uid.py()
        .import("sections")?
        .call_method1("found", (uid, section, cid))
}

#[pyfunction]
fn admin_edit_section<'py>(
    action: &str,
    uid: &Obj<'py>,
    section: &Obj<'py>,
    cid: &Obj<'py>,
    body: &Obj<'py>,
    actor: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = uid.py();
    let log = personal(uid)?;
    let sections = py.import("sections")?;
    match action {
        "link" => sections.call_method1("link", (uid, section, body.getattr("connection_id")?))?,
        "unlink" => sections.call_method1("unlink", (uid, section, cid))?,
        "models" => {
            sections.call_method1("set_models", (uid, section, cid, body.getattr("models")?))?
        }
        "options" => sections.call_method1("set_model_options", (uid, section, cid, body))?,
        "default" => sections.call_method1(
            "set_default",
            (
                uid,
                section,
                body.getattr("connection_id")?,
                body.getattr("model")?,
            ),
        )?,
        _ => {
            return Err(pyo3::exceptions::PyValueError::new_err(
                "unknown section action",
            ));
        }
    };
    if log {
        py.import("admin")?.getattr("log")?.call_method1(
            "info",
            (
                "администратор %d: у пользователя %d изменены разделы",
                actor.getattr("id")?,
                uid,
            ),
        )?;
    }
    if action == "unlink" {
        return Ok(py.None().into_bound(py));
    }
    sections.call_method(
        "section_out",
        (uid, section),
        Some(&obj!(py,"passport"=>false)),
    )
}

#[pyfunction]
fn admin_resource_access<'py>(
    resource: &str,
    id: &Obj<'py>,
    body: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = id.py();
    let access = py.import("access")?;
    let mcp = resource == "mcp";
    if body.is_none() {
        if mcp {
            py.import("mcp_client")?.call_method(
                "row",
                (py.None(), id),
                Some(&obj!(py,"own"=>true)),
            )?;
        } else {
            py.import("connections")?.call_method(
                "get",
                (py.None(), id),
                Some(&obj!(py,"own"=>true)),
            )?;
        }
    } else if mcp {
        admin_mcp_access(
            &db(py)?,
            id,
            body,
            &access,
            &py.import("mcp_client")?.getattr("NAME")?,
            &http(py)?,
        )?;
    } else {
        access.call_method1("set_rule", ("connection", id, body.getattr("groups")?))?;
    }
    let result = obj!(py, "groups"=>access.call_method1("rule",(resource,id))?);
    if mcp {
        result.set_item("tools", access.call_method1("tool_rules", (id,))?)?
    }
    Ok(result)
}

#[pyfunction]
fn admin_tool_policy<'py>(sid: &Obj<'py>, body: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = sid.py();
    let mcp = py.import("mcp_client")?;
    mcp.call_method("row", (py.None(), sid), Some(&obj!(py,"own"=>true)))?;
    if !body.is_none() {
        let count = admin_mcp_policy(
            &db(py)?,
            sid.extract()?,
            body.getattr("tools")?.cast()?,
            &mcp.getattr("NAME")?,
            &http(py)?,
        )?;
        py.import("admin")?.getattr("log")?.call_method1(
            "info",
            ("mcp %d: политика инструментов, правил %d", sid, count),
        )?;
    }
    admin_policy(
        py.import("mcp_sources")?
            .call_method1("policy", (sid,))?
            .cast()?,
    )
}

#[pyfunction]
fn admin_chat_options<'py>(body: &Obj<'py>, admin: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = body.py();
    let chat = py.import("chat")?;
    if !body.is_none() {
        let rounds = body.getattr("tool_rounds")?;
        chat.call_method1("set_tool_rounds", (&rounds,))?;
        py.import("admin")?.getattr("log")?.call_method1(
            "info",
            (
                "администратор %d: кругов инструментов в чате — %d",
                admin.getattr("id")?,
                rounds,
            ),
        )?;
    }
    Ok(obj!(py,"tool_rounds"=>chat.call_method0("tool_rounds")?))
}

#[pyfunction]
fn admin_knowledge_options<'py>(body: &Obj<'py>, admin: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = body.py();
    let knowledge = py.import("knowledge")?;
    if !body.is_none() {
        knowledge.call_method1("set_source", (body,))?;
        let action = if body.getattr("connection_id")?.is_truthy()? {
            "задан"
        } else {
            "снят"
        };
        py.import("admin")?.getattr("log")?.call_method1(
            "info",
            (
                "администратор %d: источник знаний %s",
                admin.getattr("id")?,
                action,
            ),
        )?;
    }
    Ok(
        obj!(py,"source"=>knowledge.call_method0("source")?,"source_off"=>knowledge.call_method0("source_off")?,
        "bases"=>knowledge.call_method0("shared_bases")?),
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    functions!(
        m,
        admin_update_mail,
        admin_directory_settings,
        admin_require_local,
        admin_target,
        admin_exclude_self,
        admin_list_accounts,
        admin_remove_account,
        admin_probe_volume,
        admin_update_addresses_request,
        admin_connections_for,
        admin_edit_connection,
        admin_sections_for,
        admin_found_for,
        admin_edit_section,
        admin_resource_access,
        admin_tool_policy,
        admin_chat_options,
        admin_knowledge_options
    )
}
