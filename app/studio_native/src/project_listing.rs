//! Запросы проекта, порядок текстовых совпадений, видимость и корзина.
use crate::agent_json::json_decode;
use crate::project_tree::project_preview;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Query<'py> = (String, List<'py>);

type Asset<'py> = (Value<'py>, Value<'py>);

fn asset<'py>(row: &Value<'py>, key: &str) -> PyResult<Asset<'py>> {
    Ok((row.get_item("user_id")?, row.get_item(key)?))
}

#[pyfunction]
pub(super) fn project_member_preview<'py>(
    rows: &List<'py>,
    chat_files: &List<'py>,
    restricted: &Value<'py>,
    source_name: &Value<'py>,
) -> PyResult<List<'py>> {
    let py = rows.py();
    let assets = PySet::empty(py)?;
    for row in rows {
        if !row.get_item("media_id")?.is_none() {
            assets.add(asset(&row, "media_id")?)?;
        }
    }
    for row in chat_files {
        assets.add(asset(&row, "id")?)?;
    }
    let hidden = restricted.call1((assets,))?;
    let visible = PyList::empty(py);
    let names = PyList::empty(py);
    for row in rows {
        if row.get_item("media_id")?.is_none() || !hidden.contains(asset(&row, "media_id")?)? {
            visible.append(row)?;
        }
    }
    for row in chat_files {
        if !hidden.contains(asset(&row, "id")?)? {
            names.append(source_name.call1((row.get_item("download_name")?,))?)?;
        }
    }
    project_preview(&visible, &names)
}

type Directory<'py> = (List<'py>, Option<(&'static str, Dict<'py>)>);

#[pyfunction]
pub(crate) fn project_folder_query<'py>(
    pid: &Value<'py>,
    parent: &Value<'py>,
    children: &List<'py>,
    now: &Value<'py>,
) -> PyResult<Directory<'py>> {
    let folders = PyList::empty(pid.py());
    for row in children {
        if row.get_item("media_id")?.is_none() {
            folders.append(row.get_item("id")?)?;
        }
    }
    if folders.is_empty() {
        return Ok((folders, None));
    }
    let sql = "WITH RECURSIVE tree(folder, id, user_id, media_id) AS ( \
        SELECT id, id, user_id, media_id FROM chat_project_files \
        WHERE project_id = :pid AND parent_id IS :parent AND media_id IS NULL \
        UNION ALL SELECT tree.folder, f.id, f.user_id, f.media_id FROM tree JOIN chat_project_files f \
        ON f.parent_id = tree.id AND f.project_id = :pid WHERE tree.media_id IS NULL \
        AND (f.expires_at IS NULL OR f.expires_at > :now)) \
        SELECT tree.folder, tree.user_id, tree.media_id, m.size FROM tree \
        LEFT JOIN media m ON m.id = tree.media_id AND m.user_id = tree.user_id WHERE tree.id != tree.folder";
    Ok((
        folders,
        Some((
            sql,
            obj!(pid.py(),"pid"=>pid,"parent"=>parent,"now"=>now.call0()?),
        )),
    ))
}

type FolderPrivacy<'py> = (Value<'py>, Option<(String, Asset<'py>)>);

#[pyfunction]
pub(crate) fn project_folder_hidden<'py>(
    uid: &Value<'py>,
    pid: &Value<'py>,
    rows: &List<'py>,
    restricted: &Value<'py>,
    protected: &str,
) -> PyResult<FolderPrivacy<'py>> {
    let assets = PySet::empty(pid.py())?;
    let mut shared = false;
    for row in rows {
        if row.get_item("media_id")?.is_truthy()? {
            let pair = asset(&row, "media_id")?;
            shared |= !pair.0.eq(uid)?;
            assets.add(pair)?;
        }
    }
    let hidden = restricted.call1((assets,))?;
    let query=shared.then(||(format!("SELECT DISTINCT user_id, media_id FROM ({protected}) \
        WHERE (user_id, media_id) IN (SELECT user_id, media_id FROM chat_project_files WHERE project_id = ? AND user_id <> ?)"),
        (pid.clone(),uid.clone())));
    Ok((hidden, query))
}

#[pyfunction]
pub(super) fn project_pending_query<'py>(
    limit: &Value<'py>,
    pid: &Value<'py>,
    after: &Value<'py>,
    row: &Value<'py>,
) -> PyResult<Query<'py>> {
    let mut sql = String::from(
        "SELECT f.seq, f.id, f.name, f.media_id, f.user_id FROM chat_project_files f \
        JOIN chat_projects p ON p.id = f.project_id \
        JOIN media m ON m.id = f.media_id AND m.user_id = f.user_id \
        LEFT JOIN project_file_fts idx ON idx.rowid = f.seq \
        JOIN users author ON author.id = f.user_id AND author.disabled = 0 \
        JOIN users owner ON owner.id = p.user_id AND owner.disabled = 0 \
        WHERE p.file_search = 1 AND idx.rowid IS NULL AND m.size BETWEEN 1 AND ? \
        AND NOT EXISTS (SELECT 1 FROM project_index_failures bad WHERE bad.file_id=f.id AND bad.media_id=f.media_id)",
    );
    let args = PyList::new(limit.py(), [limit])?;
    if !row.is_none() {
        sql.push_str(" AND f.id = ? AND f.media_id = ? LIMIT 1");
        args.append(row.get_item("id")?)?;
        args.append(row.get_item("media_id")?)?;
    } else if pid.is_none() {
        sql.push_str(" AND f.seq > ? ORDER BY f.seq LIMIT 1");
        args.append(after)?;
    } else {
        sql.push_str(" AND p.id = ? LIMIT 1");
        args.append(pid)?;
    }
    Ok((sql, args))
}

#[pyfunction]
pub(super) fn project_index_writes<'py>(pid: &Value<'py>, enabled: bool) -> PyResult<List<'py>> {
    let queries = PyList::empty(pid.py());
    queries.append((
        "UPDATE chat_projects SET file_search = ? WHERE id = ?",
        (enabled, pid),
    ))?;
    if !enabled {
        queries.append(("DELETE FROM project_index_failures WHERE file_id IN (SELECT id FROM chat_project_files WHERE project_id = ?)",(pid,)))?;
        queries.append(("DELETE FROM project_file_fts WHERE rowid IN (SELECT seq FROM chat_project_files WHERE project_id = ?)",(pid,)))?;
    }
    Ok(queries)
}

#[pyfunction]
pub(super) fn project_text_matches<'py>(
    rows: &Value<'py>,
    visible: &Value<'py>,
    protected: &Value<'py>,
    page: usize,
) -> PyResult<Dict<'py>> {
    let matches = PyDict::new(rows.py());
    for row in rows.try_iter()? {
        let row = row?;
        let pair = asset(&row, "media_id")?;
        if visible.call1(pair.clone())?.is_truthy()? && !protected.call1(pair)?.is_truthy()? {
            matches.set_item(row.get_item("id")?, row)?;
            if matches.len() > page {
                break;
            }
        }
    }
    Ok(matches)
}

#[pyfunction]
pub(super) fn project_file_matches<'py>(
    pid: &Value<'py>,
    uid: &Value<'py>,
    matches: &Dict<'py>,
    rows: &Value<'py>,
    tree_path: &Value<'py>,
    readable: &Value<'py>,
    page: usize,
) -> PyResult<List<'py>> {
    let out = PyList::empty(pid.py());
    for (_, row) in matches {
        let item = tree_path.call1((pid, &row))?.cast::<PyDict>()?.copy()?;
        item.set_item("text", row.get_item("excerpt")?)?;
        out.append(item)?;
    }
    for row in rows.try_iter()? {
        let row = row?;
        if !matches.contains(row.get_item("id")?)?
            && readable
                .call1((uid, row.get_item("user_id")?, row.get_item("media_id")?))?
                .is_truthy()?
        {
            out.append(tree_path.call1((pid, row))?)?;
        }
        if out.len() > page {
            break;
        }
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn project_visible_files<'py>(
    rows: &Value<'py>,
    uid: &Value<'py>,
    readable: &Value<'py>,
) -> PyResult<List<'py>> {
    let out = PyList::empty(rows.py());
    for row in rows.try_iter()? {
        let row = row?;
        let mid = row.get_item("media_id")?;
        if mid.is_none()
            || readable
                .call1((uid, row.get_item("user_id")?, mid))?
                .is_truthy()?
        {
            out.append(row)?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn project_chat_rows<'py>(
    rows: &List<'py>,
    visible: &Value<'py>,
    page: Option<usize>,
) -> PyResult<(List<'py>, Option<Value<'py>>)> {
    let mut cursor = None;
    let limit = page.unwrap_or(rows.len());
    if limit > 0 && rows.len() > limit {
        cursor = Some(rows.get_item(limit - 1)?.get_item("id")?);
    }
    let out = PyList::empty(rows.py());
    for row in rows.iter().take(limit) {
        if visible.call1(asset(&row, "id")?)?.is_truthy()? {
            out.append(row)?;
        }
    }
    Ok((out, cursor))
}

#[pyfunction]
pub(super) fn project_deleted_query<'py>(
    pid: &Value<'py>,
    uid: &Value<'py>,
    owner: &Value<'py>,
    since: &Value<'py>,
    root: &Value<'py>,
) -> PyResult<Value<'py>> {
    Ok((
        "SELECT t.*, m.size FROM project_file_trash t LEFT JOIN media m ON m.id=t.media_id \
        WHERE t.project_id=? AND (t.actor=? OR ?) AND t.deleted>=? \
        AND (? IS NULL OR t.root_id=?) ORDER BY t.deleted DESC, t.rowid",
        (pid, uid, owner.eq(uid)?, since, root, root),
    )
        .into_pyobject(pid.py())?
        .into_any())
}

#[pyfunction]
pub(super) fn project_trash_visible(
    uid: &Value<'_>,
    group: &Value<'_>,
    readable: &Value<'_>,
) -> PyResult<bool> {
    for row in group.try_iter()? {
        let row = row?;
        let mid = row.get_item("media_id")?;
        if mid.is_truthy()?
            && !readable
                .call1((uid, row.get_item("user_id")?, mid))?
                .is_truthy()?
        {
            return Ok(false);
        }
    }
    Ok(true)
}

#[pyfunction]
pub(crate) fn project_restore_entry<'py>(
    row: &Value<'py>,
    root: &Value<'py>,
    parent: &Value<'py>,
    restored: &Dict<'py>,
    item_id: &Value<'py>,
) -> PyResult<(Option<Value<'py>>, List<'py>)> {
    let id = row.get_item("id")?;
    let dest = if id.eq(root)? {
        Some(parent.clone())
    } else {
        restored.get_item(row.get_item("parent_id")?)?
    };
    restored.set_item(id, item_id)?;
    let records = PyList::empty(row.py());
    for source in json_decode(&row.get_item("sources")?)?.try_iter()? {
        records.append((item_id, source?))?;
    }
    Ok((dest, records))
}

#[pyfunction]
pub(crate) fn project_ttl_query<'py>(
    item_id: &Value<'py>,
    days: &Value<'py>,
    now: &Value<'py>,
) -> PyResult<Value<'py>> {
    let (ttl, until) = if days.is_truthy()? {
        (Some(days), Some(now.add(days.mul(86400)?)?))
    } else {
        (None, None)
    };
    Ok((
        &until,
        (
            "UPDATE chat_project_files SET ttl_days=?, expires_at=? WHERE id=?",
            (ttl, &until, item_id),
        ),
    )
        .into_pyobject(item_id.py())?
        .into_any())
}

#[pyfunction]
pub(super) fn chat_project_query<'py>(
    uid: &Value<'py>,
    pid: &Value<'py>,
    now: &Value<'py>,
    projects: &str,
    visible: &str,
    listing: bool,
) -> PyResult<(String, Dict<'py>)> {
    if !listing {
        return Ok((
            format!("SELECT p.*, g.role{projects} WHERE p.id = :pid AND {visible}"),
            obj!(pid.py(),"uid"=>uid,"pid"=>pid,"now"=>now),
        ));
    }
    let sql = format!(
        "SELECT p.*, g.role, (SELECT count(*) FROM chat_project_members WHERE project_id = p.id) \
        AS members, EXISTS (SELECT 1 FROM chat_project_pins WHERE user_id = :uid AND project_id = p.id) AS pinned{projects} \
        WHERE {visible} ORDER BY p.inbox DESC, pinned DESC, p.created DESC, p.id"
    );
    Ok((sql, obj!(uid.py(),"uid"=>uid,"now"=>now)))
}

#[pyfunction]
pub(super) fn chat_project_pin<'py>(
    pid: Value<'py>,
    uid: Value<'py>,
    pinned: bool,
) -> (&'static str, Asset<'py>) {
    let sql = if pinned {
        "INSERT INTO chat_project_pins(project_id,user_id) VALUES (?,?) ON CONFLICT(project_id,user_id) DO NOTHING"
    } else {
        "DELETE FROM chat_project_pins WHERE project_id=? AND user_id=?"
    };
    (sql, (pid, uid))
}

type Revoke<'py> = (&'static str, (Value<'py>,));
#[pyfunction]
pub(super) fn chat_project_revoke<'py>(uid: Value<'py>) -> (Revoke<'py>, Revoke<'py>) {
    (
        (
            "DELETE FROM chat_project_pins WHERE (project_id, user_id) IN ( \
        SELECT m.project_id, m.user_id FROM chat_project_members m JOIN chat_projects p \
        ON p.id = m.project_id WHERE p.user_id = ?)",
            (uid.clone(),),
        ),
        (
            "DELETE FROM chat_project_members WHERE project_id IN (SELECT id FROM chat_projects WHERE user_id = ?)",
            (uid,),
        ),
    )
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(project_member_preview, m)?)?;
    m.add_function(wrap_pyfunction!(project_folder_query, m)?)?;
    m.add_function(wrap_pyfunction!(project_folder_hidden, m)?)?;
    m.add_function(wrap_pyfunction!(project_pending_query, m)?)?;
    m.add_function(wrap_pyfunction!(project_index_writes, m)?)?;
    m.add_function(wrap_pyfunction!(project_text_matches, m)?)?;
    m.add_function(wrap_pyfunction!(project_file_matches, m)?)?;
    m.add_function(wrap_pyfunction!(project_visible_files, m)?)?;
    m.add_function(wrap_pyfunction!(project_chat_rows, m)?)?;
    m.add_function(wrap_pyfunction!(project_deleted_query, m)?)?;
    m.add_function(wrap_pyfunction!(project_trash_visible, m)?)?;
    m.add_function(wrap_pyfunction!(project_restore_entry, m)?)?;
    m.add_function(wrap_pyfunction!(project_ttl_query, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_query, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_pin, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_revoke, m)?)?;
    Ok(())
}
