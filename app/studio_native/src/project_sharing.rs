//! Участники проектов чата и записи файлов. Проверка прав предшествует изменению состава.
use crate::share_folders::project_members;
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[pyfunction]
pub(super) fn dialog_project_owner<'py>(
    db: &Obj<'py>,
    pid: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT * FROM chat_projects WHERE id = ? AND user_id = ?",
        (pid, uid),
    )
}

#[pyfunction]
pub(super) fn dialog_project_scope<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    uid: i64,
) -> PyResult<Option<Obj<'py>>> {
    let row = db.one(
        "SELECT p.id FROM chats c JOIN chat_projects p ON p.id = c.project_id \
        WHERE c.id = ? AND c.user_id = ? AND c.deleted IS NULL AND p.inbox = 0",
        (chat, uid),
    )?;
    if row.is_none() {
        Ok(None)
    } else {
        Ok(Some(row.get_item("id")?))
    }
}

#[pyfunction]
pub(super) fn dialog_project_create<'py>(
    db: &Obj<'py>,
    pid: &Obj<'py>,
    uid: i64,
    fields: (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>),
    now: f64,
) -> PyResult<()> {
    let (name, description, context, memory) = fields;
    db.run(
        "INSERT INTO chat_projects(id, user_id, name, description, context, memory_on, created) \
        VALUES (?, ?, ?, ?, ?, ?, ?)",
        (pid, uid, name, description, context, memory, now),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn dialog_project_members<'py>(
    db: &Obj<'py>,
    pid: &Obj<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    project_members(&db.run(
        "SELECT u.id, u.login, u.disabled, g.role, g.expires \
        FROM chat_project_members g JOIN users u ON u.id = g.user_id \
        WHERE g.project_id = ? ORDER BY u.login",
        (pid,),
    )?)
}

#[pyfunction]
pub(super) fn dialog_project_recipient<'py>(
    db: &Obj<'py>,
    uid: i64,
    login: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let key = login.call_method0("strip")?.call_method0("lower")?;
    let recipients = db.all(
        "SELECT id FROM users WHERE (login = ? OR email = ?) AND disabled = 0",
        (&key, &key),
    )?;
    if recipients.len()? != 1 {
        return Ok(None);
    }
    let id = recipients.get_item(0)?.get_item("id")?;
    Ok(if id.eq(uid)? { None } else { Some(id) })
}

#[pyfunction]
pub(super) fn dialog_project_grant<'py>(
    db: &Obj<'py>,
    pid: &Obj<'py>,
    member: &Obj<'py>,
    role: &Obj<'py>,
    expires: &Obj<'py>,
) -> PyResult<i64> {
    db.run(
        "INSERT INTO chat_project_members(project_id, user_id, role, expires) VALUES (?, ?, ?, ?) ON \
        CONFLICT(project_id, user_id) DO NOTHING",
        (pid, member, role, expires),
    )?.getattr("rowcount")?.extract()
}

#[pyfunction]
pub(super) fn dialog_project_role<'py>(
    db: &Obj<'py>,
    role: &Obj<'py>,
    pid: &Obj<'py>,
    member: &Obj<'py>,
) -> PyResult<i64> {
    db.run(
        "UPDATE chat_project_members SET role = ? WHERE project_id = ? AND user_id = ?",
        (role, pid, member),
    )?
    .getattr("rowcount")?
    .extract()
}

#[pyfunction]
pub(super) fn dialog_project_revoke<'py>(
    db: &Obj<'py>,
    pid: &Obj<'py>,
    member: &Obj<'py>,
) -> PyResult<i64> {
    db.run(
        "DELETE FROM chat_project_members WHERE project_id = ? AND user_id = ?",
        (pid, member),
    )?
    .getattr("rowcount")?
    .extract()
}

#[pyfunction]
pub(super) fn dialog_folder_touch<'py>(
    db: &Obj<'py>,
    when: &Obj<'py>,
    parent: &Obj<'py>,
    pid: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "UPDATE chat_project_files SET mtime = ? WHERE id = ? AND project_id = ? AND media_id IS NULL",
        (when, parent, pid),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn dialog_results_project<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT project_id, protected_used FROM chats WHERE id=? AND user_id=? AND deleted IS NULL",
        (chat, uid),
    )
}

#[pyfunction]
pub(super) fn dialog_results_count<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    uid: &Obj<'py>,
    message: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT c.protected_used, (SELECT count(*) FROM attachments WHERE message_id = msg.id AND \
        kind = 'document') FROM chats c JOIN messages msg ON msg.chat_id = c.id WHERE c.id = ? AND \
        c.user_id = ? AND c.deleted IS NULL AND msg.id = ? AND msg.status = 'streaming' AND \
        msg.role = 'assistant'",
        (chat, uid, message),
    )
}

#[pyfunction]
pub(super) fn dialog_project_media<'py>(
    db: &Obj<'py>,
    pid: &Obj<'py>,
    mid: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.run(
        "SELECT id, name, parent_id, user_id FROM chat_project_files WHERE project_id = ? AND \
        media_id = ? AND (expires_at IS NULL OR expires_at>?) ORDER BY created, id",
        (pid, mid, now),
    )
}

#[pyfunction]
pub(super) fn dialog_folder_match<'py>(
    db: &Obj<'py>,
    pid: &Obj<'py>,
    parent: &Obj<'py>,
    key: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT id FROM chat_project_files WHERE project_id = ? AND parent_id IS ? AND name_key = ? \
        AND media_id IS NULL",
        (pid, parent, key),
    )
}

#[pyfunction]
pub(super) fn dialog_has_children<'py>(db: &Obj<'py>, item: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT 1 FROM chat_project_files WHERE parent_id = ? LIMIT 1",
        (item,),
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(dialog_project_owner, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_project_scope, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_project_create, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_project_members, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_project_recipient, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_project_grant, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_project_role, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_project_revoke, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_folder_touch, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_results_project, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_results_count, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_project_media, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_folder_match, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_has_children, m)?)?;
    Ok(())
}
