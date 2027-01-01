//! Ограничения панели администратора, настройки доступа и отчёт о хранилище.
use crate::{
    access_listing::access_open,
    account_actions::{
        admin_cli_result, admin_directory_row, admin_replace_policy, admin_save_allowlist,
    },
    admin_store::admin_bind_ldap,
    admin_view::{admin_allowlist, admin_patch},
    agent_json::{default_json, json_decode},
    project_grants::access_predicate,
    service_records::service_setting,
    snapshot_index::snapshot_directory,
    sqlite::{Obj, write_nested},
};
use pyo3::exceptions::{PyFileNotFoundError, PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString, PyTuple};

type Dict<'py> = Bound<'py, PyDict>;
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Probe<'py> = (Obj<'py>, Obj<'py>, Option<usize>, Option<Obj<'py>>);

#[pyfunction]
fn access_permitted<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    kind: &Obj<'py>,
    item: &Obj<'py>,
    tool: &Obj<'py>,
    admin: &Obj<'py>,
) -> PyResult<bool> {
    Ok(uid.is_none()
        || admin.call1((uid,))?.is_truthy()?
        || access_open(db, uid, kind, item, tool)?)
}

#[pyfunction]
fn access_shared_filter<'py>(
    uid: &Obj<'py>,
    kind: &Obj<'py>,
    column: &str,
    admin: &Obj<'py>,
) -> PyResult<(String, Bound<'py, PyTuple>)> {
    if uid.is_none() || admin.call1((uid,))?.is_truthy()? {
        return Ok(("1".into(), PyTuple::empty(uid.py())));
    }
    access_predicate(uid, kind, column)
}

#[pyfunction]
pub(super) fn admin_local_user<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    require: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let user = require.call1((request,))?;
    let row = admin_directory_row(db, &user.getattr("id")?)?;
    Ok((!row.is_none() && row.get_item(0)?.is_none()).then_some(user))
}

#[pyfunction]
pub(super) fn admin_finish_probe<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    uid: &Obj<'py>,
    kind: &Obj<'py>,
    result: &Obj<'py>,
    hooks: Triple<'py>,
) -> PyResult<bool> {
    let (auth, require, now) = hooks;
    auth.call_method1("recheck", (request,))?;
    auth.call_method1("require_admin", (request,))?;
    require.call1((uid,))?;
    if !result.is_truthy()? || result.call_method1("get", ("warning",))?.eq("changed")? {
        return Ok(false);
    }
    let ok = u8::from(result.contains("model")?).into_pyobject(db.py())?;
    admin_cli_result(db, kind, &now.call0()?, &ok)?;
    Ok(true)
}

const SELF: &str = "свой пароль меняют в «Настройках» → «Защита»";
const LDAP_PASSWORD: &str = "Пароль этой учётной записи меняется в Active Directory";

#[pyfunction]
pub(super) fn admin_prepare_change<'py>(
    uid: &Obj<'py>,
    user: &Obj<'py>,
    admin: &Obj<'py>,
    body: &Obj<'py>,
    pattern: &str,
    check_self: &Obj<'py>,
    validate: &Obj<'py>,
) -> PyResult<(Dict<'py>, bool)> {
    let py = uid.py();
    let disabled = body.getattr("disabled")?.extract::<Option<bool>>()?;
    let role = body.getattr("is_admin")?.extract::<Option<bool>>()?;
    if disabled == Some(true) || role == Some(false) {
        check_self.call1((admin, uid))?;
    }
    let password = body.getattr("password")?;
    if !password.is_none() && uid.eq(admin.getattr("id")?)? {
        return Err(PyValueError::new_err((409, "self", SELF)));
    }
    let login = body.getattr("login")?;
    let name = body.getattr("name")?;
    let changes = match admin_patch(
        py,
        login.extract()?,
        name.extract()?,
        role,
        disabled,
        pattern,
    ) {
        Ok(changes) => changes,
        Err(err) if err.is_instance_of::<PyValueError>(py) => {
            let reason = if err.value(py).str()? == "login" {
                (422, "login", "логин — 2–32 знака: латиница, цифры, . _ -")
            } else {
                (422, "name", "нужно имя")
            };
            return Err(PyValueError::new_err(reason));
        }
        Err(err) => return Err(err),
    };
    if !password.is_none() {
        if user.get_item("ldap")?.is_truthy()? {
            return Err(PyValueError::new_err((409, "ldap_password", LDAP_PASSWORD)));
        }
        validate.call1((password,))?;
    }
    let verify = disabled == Some(false)
        && user.get_item("disabled")?.is_truthy()?
        && user.get_item("ldap")?.is_truthy()?;
    Ok((changes, verify))
}

#[pyfunction]
pub(super) fn admin_password_link<'py>(
    user: &Obj<'py>,
    uid: &Obj<'py>,
    actor: &Obj<'py>,
    mail: &Obj<'py>,
    accounts: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    if user.get_item("ldap")?.is_truthy()? {
        return Err(PyValueError::new_err(("ldap_password", LDAP_PASSWORD)));
    }
    if uid.eq(actor)? {
        return Err(PyValueError::new_err(("self", SELF)));
    }
    if user.get_item("disabled")?.is_truthy()? || !user.get_item("email")?.is_truthy()? {
        return Err(PyValueError::new_err((
            "email",
            "Нужна активная учётка с подтверждённой почтой.",
        )));
    }
    if !mail
        .call_method1("configured", (mail.call_method0("settings")?,))?
        .is_truthy()?
    {
        return Err(PyErr::from_value(mail.call_method0("unset")?));
    }
    accounts.call_method1("throttle", ("forgot-user", uid.str()?, 5, 900))?;
    accounts.call_method1(
        "new_token",
        (
            uid,
            "reset",
            user.get_item("email")?,
            accounts.getattr("RESET_SEC")?,
        ),
    )
}

#[pyfunction]
pub(super) fn admin_directory_binding<'py>(
    db: &Obj<'py>,
    uid: i64,
    guid: &Obj<'py>,
    check: &Obj<'py>,
    new: &Obj<'py>,
    record: &Obj<'py>,
) -> PyResult<Option<Vec<Obj<'py>>>> {
    check.call1((uid,))?;
    let stamp = PyString::new(db.py(), &format!("ldap:{}", new.call0()?));
    let digests = admin_bind_ldap(db, uid, guid, &stamp)?;
    if digests.is_some() {
        record.call1((uid, "ldap_link"))?;
    }
    Ok(digests)
}

#[pyfunction]
fn admin_listed_addresses<'py>(entries: &Obj<'py>, comments: &Dict<'py>) -> PyResult<Dict<'py>> {
    let visible = PyDict::new(entries.py());
    for entry in entries.try_iter()? {
        let entry = entry?;
        if let Some(comment) = comments.get_item(&entry)? {
            visible.set_item(entry, comment)?;
        }
    }
    Ok(obj!(entries.py(),"entries"=>entries,"comments"=>visible))
}

#[pyfunction]
fn admin_update_addresses<'py>(
    db: &Obj<'py>,
    body: &Obj<'py>,
    upstream: &Obj<'py>,
    comments: &Obj<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let expected = body.getattr("expected_entries")?;
    if !expected.is_none() && expected.ne(upstream.call_method0("allowlist")?)? {
        return Ok(None);
    }
    let mut supplied = body.getattr("comments")?;
    if supplied.is_none() {
        supplied = comments.call0()?;
    }
    let parsed = PyList::empty(db.py());
    for item in body.getattr("entries")?.try_iter()? {
        let text = item?;
        let entry = match upstream.call_method1("parse_entry", (&text,)) {
            Ok(entry) => entry,
            Err(err) if err.is_instance_of::<PyValueError>(db.py()) => {
                let sample = text
                    .extract::<&str>()?
                    .chars()
                    .take(100)
                    .collect::<String>();
                return Err(PyValueError::new_err(sample));
            }
            Err(err) => return Err(err),
        };
        parsed.append((text, entry))?;
    }
    let result = admin_allowlist(&parsed, supplied.cast()?)?;
    let fields = result.as_any();
    admin_save_allowlist(
        db,
        &default_json(&fields.get_item("entries")?)?,
        &default_json(&fields.get_item("comments")?)?,
    )?;
    Ok(Some(result))
}

#[pyfunction]
fn admin_valid_tools(tools: &Obj<'_>, pattern: &Obj<'_>) -> PyResult<bool> {
    for tool in tools.try_iter()? {
        if !pattern.call_method1("fullmatch", (tool?,))?.is_truthy()? {
            return Ok(false);
        }
    }
    Ok(true)
}

// Инструмент может временно исчезнуть из каталога, поэтому проверяем только имя.
fn validate_tools(tools: &Obj<'_>, pattern: &Obj<'_>, exception: &Obj<'_>) -> PyResult<()> {
    if !admin_valid_tools(tools, pattern)? {
        let detail = obj!(tools.py(),"code"=>"tool","message"=>"неверное имя инструмента MCP");
        return Err(PyErr::from_value(exception.call1((422, detail))?));
    }
    Ok(())
}

#[pyfunction]
pub(super) fn admin_mcp_access<'py>(
    db: &Obj<'py>,
    sid: &Obj<'py>,
    body: &Obj<'py>,
    access: &Obj<'py>,
    pattern: &Obj<'py>,
    exception: &Obj<'py>,
) -> PyResult<()> {
    let tools = body.getattr("tools")?;
    validate_tools(&tools, pattern, exception)?;
    write_nested(db, || {
        access.call_method1("set_rule", ("mcp", sid, body.getattr("groups")?))?;
        access.call_method1("set_tool_rules", (sid, tools))?;
        Ok(())
    })
}

#[pyfunction]
pub(super) fn admin_mcp_policy<'py>(
    db: &Obj<'py>,
    sid: i64,
    tools: &Dict<'py>,
    pattern: &Obj<'py>,
    exception: &Obj<'py>,
) -> PyResult<usize> {
    validate_tools(tools, pattern, exception)?;
    write_nested(db, || admin_replace_policy(db, sid, tools))
}

#[pyfunction]
fn admin_address_comments<'py>(db: &Obj<'py>) -> PyResult<Obj<'py>> {
    let row = service_setting(db, &PyString::new(db.py(), "allowlist_comments"))?;
    if row.is_truthy()? {
        json_decode(&row.get_item("value")?)
    } else {
        Ok(PyDict::new(db.py()).into_any())
    }
}

#[pyfunction]
pub(super) fn admin_save_addresses<'py>(
    db: &Obj<'py>,
    body: &Obj<'py>,
    upstream: &Obj<'py>,
    comments: &Obj<'py>,
    exception: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = db.py();
    match admin_update_addresses(db, body, upstream, comments) {
        Ok(Some(saved)) => Ok(saved),
        Ok(None) => {
            let detail = obj!(py,"code"=>"allowlist_changed","message"=>"Список адресов изменился. Откройте раздел заново");
            Err(PyErr::from_value(exception.call1((409, detail))?))
        }
        Err(e) if e.is_instance_of::<PyValueError>(py) => {
            let message = format!(
                "«{}» — не IP:порт и не имя:порт (имя — только для https)",
                e.value(py).str()?
            );
            Err(PyErr::from_value(exception.call1((
                422,
                obj!(py,"code"=>"entry","message"=>message),
            ))?))
        }
        Err(e) => Err(e),
    }
}

#[pyfunction]
pub(super) fn admin_smtp_edit<'py>(
    mail: &Obj<'py>,
    body: &Obj<'py>,
) -> PyResult<(Obj<'py>, Obj<'py>, bool)> {
    let previous = mail.call_method0("settings")?;
    let config = mail.call_method1("prepare_settings", (body,))?;
    let confirm = previous.get_item("host")?.is_truthy()?
        && mail
            .call_method1("destination", (&config,))?
            .ne(mail.call_method1("destination", (&previous,))?)?;
    Ok((previous, config, confirm))
}

#[pyfunction]
pub(super) fn admin_check_settings<'py>(
    request: &Obj<'py>,
    previous: &Obj<'py>,
    checks: Pair<'py>,
    current: &Obj<'py>,
    service: &str,
    exception: &Obj<'py>,
) -> PyResult<()> {
    checks.0.call1((request,))?;
    checks.1.call1((request,))?;
    if current.call0()?.ne(previous)? {
        let detail = obj!(request.py(),"code"=>format!("{}_changed",service.to_ascii_lowercase()),"message"=>format!("Настройки {service} изменились. Обновите страницу"));
        return Err(PyErr::from_value(exception.call1((409, detail))?));
    }
    Ok(())
}

#[pyfunction]
fn admin_save_cleaner<'py>(
    cleaner: &Obj<'py>,
    body: &Obj<'py>,
    queue: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let forced = cleaner.call_method0("forced")?.is_truthy()?;
    let settings = cleaner.call_method1("save_settings", (body,))?;
    if forced && !settings.get_item("forced")?.is_truthy()? {
        queue.call0()?;
    }
    Ok(settings)
}

#[pyfunction]
pub(super) fn admin_storage_probe<'py>(
    media_dir: &Obj<'py>,
    pattern: &str,
    usage: &Obj<'py>,
) -> PyResult<(Probe<'py>, Option<String>)> {
    let py = media_dir.py();
    let disk = usage.call1((media_dir,))?;
    let scan = || -> PyResult<(usize, Option<Obj<'py>>)> {
        let folder = media_dir.call_method1("joinpath", ("backup",))?;
        let (count, name) = snapshot_directory(&folder, pattern, false)?;
        let newest = match name {
            Some(name) if name.is_truthy()? => Some(
                folder
                    .call_method1("joinpath", (name,))?
                    .call_method0("stat")?
                    .getattr("st_mtime")?,
            ),
            _ => None,
        };
        Ok((count, newest))
    };
    let (count, newest, error) = match scan() {
        Ok((count, newest)) => (Some(count), newest, None),
        Err(err) if err.is_instance_of::<PyFileNotFoundError>(py) => (Some(0), None, None),
        Err(err) if err.is_instance_of::<PyOSError>(py) => {
            (None, None, Some(err.get_type(py).name()?.to_string()))
        }
        Err(err) => return Err(err),
    };
    Ok((
        (disk.getattr("free")?, disk.getattr("total")?, count, newest),
        error,
    ))
}

#[pyfunction]
fn admin_record_check(
    db: &Obj<'_>,
    done: &Obj<'_>,
    failed: &Obj<'_>,
    save: &Obj<'_>,
) -> PyResult<()> {
    if done.call_method0("cancelled")?.is_truthy()?
        || done.call_method0("exception")?.is_truthy()?
    {
        return Ok(());
    }
    let result = done.call_method0("result")?;
    if !result.is_none() && !result.is(failed) {
        save.call((db, result), Some(&obj!(db.py(),"notified"=>true)))?;
    }
    Ok(())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(access_permitted, m)?)?;
    m.add_function(wrap_pyfunction!(access_shared_filter, m)?)?;
    m.add_function(wrap_pyfunction!(admin_local_user, m)?)?;
    m.add_function(wrap_pyfunction!(admin_finish_probe, m)?)?;
    m.add_function(wrap_pyfunction!(admin_prepare_change, m)?)?;
    m.add_function(wrap_pyfunction!(admin_password_link, m)?)?;
    m.add_function(wrap_pyfunction!(admin_directory_binding, m)?)?;
    m.add_function(wrap_pyfunction!(admin_listed_addresses, m)?)?;
    m.add_function(wrap_pyfunction!(admin_update_addresses, m)?)?;
    m.add_function(wrap_pyfunction!(admin_valid_tools, m)?)?;
    m.add_function(wrap_pyfunction!(admin_mcp_access, m)?)?;
    m.add_function(wrap_pyfunction!(admin_mcp_policy, m)?)?;
    m.add_function(wrap_pyfunction!(admin_address_comments, m)?)?;
    m.add_function(wrap_pyfunction!(admin_save_addresses, m)?)?;
    m.add_function(wrap_pyfunction!(admin_smtp_edit, m)?)?;
    m.add_function(wrap_pyfunction!(admin_check_settings, m)?)?;
    m.add_function(wrap_pyfunction!(admin_save_cleaner, m)?)?;
    m.add_function(wrap_pyfunction!(admin_storage_probe, m)?)?;
    m.add_function(wrap_pyfunction!(admin_record_check, m)?)?;
    Ok(())
}
