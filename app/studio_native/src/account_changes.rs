//! Расчёт последствий замены компьютера, отзыв доступов и планы очистки истории.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Tuple<'py> = Bound<'py, PyTuple>;
use crate::agent_json::json_decode;
use pyo3::exceptions::PyValueError;
use pyo3::types::{PyBool, PyBytes, PySet};

type Query<'py> = (&'static str, Tuple<'py>);

#[pyfunction]
pub(super) fn agent_replacement_query(aid: i64, now: f64) -> (&'static str, (i64, f64)) {
    (
        "SELECT (SELECT coalesce(sum(json_array_length(tabs)),0) FROM code_tabs WHERE agent_id=?1 AND json_valid(tabs)) \
        + (SELECT coalesce(sum(json_array_length(tabs)),0) FROM code_member_tabs WHERE agent_id=?1 AND json_valid(tabs)) AS tabs, \
        (SELECT count(*) FROM code_chats WHERE agent_id=?1) AS marks, \
        (SELECT count(*) FROM project_members WHERE agent_id=?1 AND (expires IS NULL OR expires>?2)) AS members, \
        (SELECT count(*) FROM mirror_copies WHERE agent=?1) AS mirrors, \
        (SELECT count(*) FROM chat_shares WHERE agent_id=?1 AND (expires IS NULL OR expires>?2)) AS shares",
        (aid, now),
    )
}

#[pyfunction]
pub(super) fn agent_replacement_writes<'py>(aid: i64, new: &Value<'py>) -> PyResult<List<'py>> {
    let updates = PyList::empty(new.py());
    let id = new.get_item("id")?;
    for col in ["panel_id", "agent_id"] {
        updates.append((
            format!("UPDATE code_place SET {col} = ? WHERE {col} = ?"),
            (aid, &id),
        ))?;
    }
    // Уникальный ключ сначала освобождается. Состояния сравнения с прежней машиной теряют силу.
    updates.append(("DELETE FROM agents WHERE id = ?", (id,)))?;
    updates.append((
        "UPDATE agents SET key_hash = ?, has_pin = ?, projects_root = ?, cc_version = ?, \
        last_seen = ?, platform = COALESCE(?, platform) WHERE id = ?",
        (
            new.get_item("key_hash")?,
            new.get_item("has_pin")?,
            new.get_item("projects_root")?,
            new.get_item("cc_version")?,
            new.get_item("last_seen")?,
            new.get_item("platform")?,
            aid,
        ),
    ))?;
    updates.append(("UPDATE mirror_pairs SET state_a = NULL, state_b = NULL, synced = NULL \
        WHERE a IN (SELECT id FROM mirror_copies WHERE agent = ?) OR b IN (SELECT id FROM mirror_copies WHERE agent = ?)",(aid,aid)))?;
    updates.append((
        "UPDATE mirror_copies SET auto = 0, held = NULL, file_revisions = NULL WHERE agent = ?",
        (aid,),
    ))?;
    Ok(updates)
}

#[pyfunction]
pub(super) fn agent_key_write<'py>(
    uid: i64,
    device: &Value<'py>,
    next_hash: &Value<'py>,
) -> PyResult<Query<'py>> {
    Ok((
        "UPDATE agents SET key_hash = ? WHERE id = ? AND key_hash = ? AND user_id = ? \
        AND EXISTS (SELECT 1 FROM users WHERE id = ? AND NOT disabled) \
        AND NOT EXISTS (SELECT 1 FROM agents WHERE key_hash = ?) RETURNING id",
        (
            next_hash,
            device.get_item("id")?,
            device.get_item("key_hash")?,
            uid,
            uid,
            next_hash,
        )
            .into_pyobject(device.py())?,
    ))
}

#[pyfunction]
pub(super) fn cli_device_owners<'py>(
    rows: &Value<'py>,
    links: &Dict<'py>,
    studio: &Value<'py>,
    allowed: &Value<'py>,
) -> PyResult<Bound<'py, PySet>> {
    let py = rows.py();
    let result = PySet::empty(py)?;
    if !studio.is_truthy()? {
        return Ok(result);
    }
    let owners = PySet::empty(py)?;
    for row in rows.try_iter()? {
        let row = row?;
        if let Some(link) = links.get_item(row.get_item("id")?)? {
            if !link.is_none()
                && link
                    .getattr("hello")?
                    .call_method1("get", ("studio",))?
                    .is(PyBool::new(py, true))
            {
                owners.add(row.get_item("user_id")?)?;
            }
        }
    }
    for owner in owners.iter() {
        if allowed.call1((&owner,))?.is_truthy()? {
            result.add(owner)?;
        }
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn agent_installer<'py>(
    header: &str,
    now: f64,
    lifetime: f64,
    decrypt: &Value<'py>,
) -> PyResult<Value<'py>> {
    let invalid = || PyValueError::new_err(());
    let (scheme, token) = header.split_once(' ').ok_or_else(invalid)?;
    if !scheme.eq_ignore_ascii_case("bearer") || token.is_empty() || token.chars().count() > 512 {
        return Err(invalid());
    }
    let fields = json_decode(&decrypt.call1((PyBytes::new(decrypt.py(), token.as_bytes()),))?)?;
    let fields = fields.cast::<PyList>().map_err(|_| invalid())?;
    if fields.len() != 3 || !fields.get_item(0)?.eq("linux-install")? {
        return Err(invalid());
    }
    let age = now - fields.get_item(2)?.extract::<f64>()?;
    if !(0.0..lifetime).contains(&age) {
        return Err(invalid());
    }
    fields.get_item(1)
}

#[pyfunction]
pub(super) fn account_history_counts(uid: i64, jobs: usize) -> (&'static str, (i64, usize)) {
    (
        "SELECT (SELECT count(*) FROM chat_projects WHERE inbox=0 AND user_id=?1) AS projects, \
        (SELECT count(*) FROM chat_project_members m JOIN chat_projects p ON p.id=m.project_id WHERE p.user_id=?1) AS access, \
        (SELECT count(*) FROM media WHERE user_id=?1) AS files, \
        (SELECT count(*) FROM chat_project_files f JOIN chat_projects p ON p.id=f.project_id WHERE p.user_id=?1 \
        AND p.user_id!=f.user_id AND f.media_id IS NOT NULL AND p.inbox=0) AS moved, ?2 AS jobs, \
        (SELECT count(*) FROM agents WHERE user_id=?1) AS agents, \
        (SELECT count(*) FROM cleaner_deletions WHERE user_id=?1) AS external",
        (uid, jobs),
    )
}

#[pyfunction]
pub(super) fn account_export_selection<'py>(
    py: Python<'py>,
    sections: Vec<String>,
    selection: Option<&str>,
) -> PyResult<Option<Tuple<'py>>> {
    let Some(selection) = selection else {
        return Ok(None);
    };
    let chosen = selection
        .split(',')
        .collect::<std::collections::HashSet<_>>();
    let items = sections
        .into_iter()
        .filter(|s| chosen.contains(s.as_str()))
        .collect::<Vec<_>>();
    PyTuple::new(py, items).map(Some)
}

type Writes = Vec<(String, (i64,))>;
fn remove_owned(uid: i64, tables: &[&str]) -> Writes {
    tables
        .iter()
        .map(|name| (format!("DELETE FROM {name} WHERE user_id = ?"), (uid,)))
        .collect()
}

#[pyfunction]
pub(super) fn emergency_deletions(uid: i64) -> Writes {
    remove_owned(
        uid,
        &[
            "chat_shares",
            "file_links",
            "project_links",
            "push_subs",
            "ntfy_devices",
            "ntfy_settings",
            "email_tokens",
            "studio_cli_turns",
        ],
    )
}

#[pyfunction]
pub(super) fn revoked_notices(
    projects: &Value<'_>,
    shares: i64,
    files: i64,
) -> PyResult<Vec<(&'static str, Option<&'static str>)>> {
    let mut events = Vec::new();
    if projects.is_truthy()? {
        events.push(("project_member_remove", None));
    }
    if shares != 0 {
        events.push(("share_revoke", Some("all")));
    }
    if files != 0 {
        events.push(("file_link_revoke", Some("all")));
    }
    Ok(events)
}

#[pyfunction]
pub(super) fn history_deletions(uid: i64) -> (Writes, Writes) {
    let mut before = remove_owned(uid, &["attachments", "chats", "chat_daily_usage"]);
    before.push((
        "DELETE FROM cleaner_contexts WHERE resource = 'manual' AND user_id = ?".into(),
        (uid,),
    ));
    // Перенос файлов участников выполняется сервером между двумя частями одной транзакции.
    let mut after = remove_owned(uid, &["chat_project_files", "project_file_trash"]);
    after.push((
        "DELETE FROM chat_projects WHERE user_id = ? AND inbox = 0".into(),
        (uid,),
    ));
    after.push((
        "UPDATE chat_projects SET description = '', context = '' WHERE user_id = ? AND inbox = 1"
            .into(),
        (uid,),
    ));
    after.extend(remove_owned(
        uid,
        &[
            "chat_shares",
            "images",
            "videos",
            "transcripts",
            "voices",
            "speeches",
            "scans",
            "translations",
            "code_chats",
            "code_tabs",
            "code_member_tabs",
            "code_place",
            "media",
            "user_memory",
            "file_links",
            "kb_documents",
            "knowledge_bases",
            "kb_completed",
            "project_links",
            "mcp_section_jobs",
        ],
    ));
    for table in ["code_attention", "chat_shares"] {
        after.push((
            format!(
                "DELETE FROM {table} WHERE agent_id IN (SELECT id FROM agents WHERE user_id = ?)"
            ),
            (uid,),
        ));
    }
    (before, after)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(agent_replacement_query, m)?)?;
    m.add_function(wrap_pyfunction!(agent_replacement_writes, m)?)?;
    m.add_function(wrap_pyfunction!(agent_key_write, m)?)?;
    m.add_function(wrap_pyfunction!(cli_device_owners, m)?)?;
    m.add_function(wrap_pyfunction!(agent_installer, m)?)?;
    m.add_function(wrap_pyfunction!(account_history_counts, m)?)?;
    m.add_function(wrap_pyfunction!(account_export_selection, m)?)?;
    m.add_function(wrap_pyfunction!(emergency_deletions, m)?)?;
    m.add_function(wrap_pyfunction!(revoked_notices, m)?)?;
    m.add_function(wrap_pyfunction!(history_deletions, m)?)?;
    Ok(())
}
