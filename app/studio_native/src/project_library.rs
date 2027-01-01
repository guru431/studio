//! Дерево и операции над группами файлов проекта. Владелец и права проверяются сервером.
use crate::project_listing::{project_restore_entry, project_ttl_query};
use crate::project_tree::project_reparent;
use crate::sqlite::{Db, Obj as Value};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString, PyTuple};
type List<'py> = Bound<'py, PyList>;
type Pair<'py> = (Value<'py>, Value<'py>);
type Three<'py> = (Value<'py>, Value<'py>, Value<'py>);

#[pyfunction]
pub(super) fn project_tree_query<'py>(
    pid: &Value<'py>,
    target: &Value<'py>,
    now: &Value<'py>,
    children: bool,
) -> (String, Three<'py>) {
    let (fields, condition, order) = if children {
        (
            "f.*, m.size, m.mime, m.rel_path",
            "f.parent_id IS ?",
            " ORDER BY f.media_id IS NOT NULL, f.name_key, f.id",
        )
    } else {
        ("f.*, m.rel_path, m.mime", "f.id = ?", "")
    };
    (
        format!(
            "SELECT {fields} FROM chat_project_files f LEFT JOIN media m ON m.id = f.media_id \
           AND m.user_id = f.user_id WHERE f.project_id = ? AND {condition} \
           AND (f.expires_at IS NULL OR f.expires_at>?){order}"
        ),
        (pid.clone(), target.clone(), now.clone()),
    )
}

const TOUCH: &str =
    "UPDATE chat_project_files SET mtime = ? WHERE id = ? AND project_id = ? AND media_id IS NULL";

#[pyfunction]
pub(super) fn project_preserve_members<'py>(
    db: &Value<'py>,
    uid: i64,
    inbox: &Value<'py>,
    available: &Value<'py>,
    now: &Value<'py>,
) -> PyResult<()> {
    let shared = db.all(
        "SELECT f.* FROM chat_project_files f JOIN chat_projects p ON p.id=f.project_id \
      JOIN media m ON m.id=f.media_id AND m.user_id=f.user_id \
      WHERE p.user_id=? AND p.inbox=0 AND f.user_id!=? ORDER BY f.created,f.id",
        (uid, uid),
    )?;
    for row in shared.try_iter()? {
        let row = row?;
        let pid = inbox.call1((row.get_item("user_id")?,))?;
        let title = available.call1((&pid, db.py().None(), row.get_item("name")?))?;
        db.run("UPDATE chat_project_files SET project_id=?,parent_id=NULL,name=?,name_key=? WHERE id=?",
              (pid,&title,title.call_method0("casefold")?,row.get_item("id")?))?;
    }
    let rows=db.all("SELECT id, project_id, parent_id, user_id, name FROM chat_project_files \
      WHERE project_id IN (SELECT DISTINCT f.project_id FROM chat_project_files f \
      JOIN chat_projects p ON p.id = f.project_id WHERE f.user_id = ? AND (p.user_id != ? OR p.inbox = 1)) \
      ORDER BY name_key, id",(uid,uid))?;
    let stamp = now.call0()?;
    for pair in project_reparent(&rows, uid)? {
        let row = pair.get_item(0)?;
        let pid = row.get_item("project_id")?;
        let dest = pair.get_item(1)?;
        let title = available.call1((&pid, &dest, row.get_item("name")?))?;
        db.run(
            "UPDATE chat_project_files SET parent_id = ?, name = ?, name_key = ? WHERE id = ?",
            (
                &dest,
                &title,
                title.call_method0("casefold")?,
                row.get_item("id")?,
            ),
        )?;
        if !dest.is_none() {
            db.run(TOUCH, (&stamp, dest, pid))?;
        }
    }
    Ok(())
}

#[pyfunction]
pub(super) fn project_results<'py>(
    db: &Value<'py>,
    uid: i64,
    folder: Three<'py>,
    files: &Value<'py>,
    sid: &Value<'py>,
    now: &Value<'py>,
    handlers: Three<'py>,
) -> PyResult<List<'py>> {
    let py = db.py();
    let (pid, folder_id, title) = folder;
    let (available, new_id, add) = handlers;
    if db
        .one(
            "SELECT 1 FROM chat_project_files WHERE id=? AND project_id=? AND media_id IS NULL",
            (&folder_id, &pid),
        )?
        .is_none()
    {
        let name = available.call1((&pid, py.None(), title))?;
        add.call1((&folder_id, uid, &pid, py.None(), name, now))?;
    }
    let names = PyList::empty(py);
    for file in files.try_iter()? {
        let (raw, mid) = file?.extract::<Pair<'py>>()?;
        let existing=db.one("SELECT id,name FROM chat_project_files WHERE project_id=? AND parent_id=? AND media_id=?",
                            (&pid,&folder_id,&mid))?;
        let (id, name) = if existing.is_none() {
            let name = available.call1((&pid, &folder_id, raw))?;
            let id = new_id.call0()?;
            add.call1((&id, uid, &pid, &folder_id, &name, now, mid, "chat", now))?;
            (id, name)
        } else {
            (existing.get_item(0)?, existing.get_item(1)?)
        };
        if !sid.is_none() {
            db.run(
                "INSERT OR IGNORE INTO chat_project_mcp_sources(file_id,server_id) VALUES(?,?)",
                (id, sid),
            )?;
        }
        names.append(name)?;
    }
    Ok(names)
}

#[pyfunction]
pub(super) fn project_path_id<'py>(
    db: &Value<'py>,
    uid: i64,
    pid: &Value<'py>,
    path: &str,
    depth: usize,
    normalize: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    let count = path.split(['\\', '/']).count();
    if count > depth.saturating_add(1) {
        return Ok(None);
    }
    let mut parent = None;
    for (index, name) in path.split(['\\', '/']).enumerate() {
        let key = normalize.call1((name,))?.call_method0("casefold")?;
        let row = db.one(
            "SELECT id, media_id FROM chat_project_files WHERE project_id=? AND parent_id IS ? \
                       AND name_key=? AND user_id=?",
            (pid, parent, key, uid),
        )?;
        if row.is_none() || row.get_item("media_id")?.is_truthy()? != (index + 1 == count) {
            return Ok(None);
        }
        parent = Some(row.get_item("id")?);
    }
    Ok(parent)
}

#[pyfunction]
pub(super) fn project_restore_tree<'py>(
    db: &Value<'py>,
    pid: &Value<'py>,
    group: &List<'py>,
    root: &Value<'py>,
    handlers: Three<'py>,
    now: &Value<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = group.py();
    let restored = PyDict::new(py);
    let (available, new_id, add) = handlers;
    let original = group.get_item(0)?;
    let mut parent = original.get_item("parent_id")?;
    if parent.is_truthy()?
        && db
            .one(
                "SELECT 1 FROM chat_project_files WHERE project_id=? AND id=?",
                (pid, &parent),
            )?
            .is_none()
    {
        parent = py.None().into_bound(py);
    }
    let title = available.call1((pid, &parent, original.get_item("name")?))?;
    for row in group {
        let id = new_id.call0()?;
        let (dest, sources) = project_restore_entry(&row, root, &parent, &restored, &id)?;
        let name = if row.get_item("id")?.eq(root)? {
            title.clone()
        } else {
            available.call1((pid, &dest, row.get_item("name")?))?
        };
        add.call1((
            &id,
            row.get_item("user_id")?,
            pid,
            dest,
            name,
            row.get_item("created")?,
            row.get_item("media_id")?,
            row.get_item("source_section")?,
            row.get_item("mtime")?,
        ))?;
        let days = row.get_item("ttl_days")?;
        if days.is_truthy()? {
            let query = project_ttl_query(&id, &days, &now.call0()?)?.get_item(1)?;
            db.call_method1("execute", query.cast_into::<PyTuple>()?)?;
        }
        db.batch(
            "INSERT OR IGNORE INTO chat_project_mcp_sources(file_id,server_id) VALUES (?,?)",
            sources,
        )?;
    }
    if !parent.is_none() {
        db.run(TOUCH, (now.call0()?, &parent, pid))?;
    }
    db.run(
        "DELETE FROM project_file_trash WHERE project_id=? AND root_id=?",
        (pid, root),
    )?;
    Ok(obj!(py,"id"=>restored.as_any().get_item(root)?,"name"=>title,"parent"=>parent))
}

type Search<'py> = (
    Option<(&'static str, Three<'py>)>,
    (&'static str, Three<'py>),
    Option<(&'static str, Pair<'py>)>,
);

#[pyfunction]
pub(super) fn project_search_queries<'py>(
    pid: Value<'py>,
    query: Value<'py>,
    pattern: Value<'py>,
    now: Value<'py>,
    indexed: bool,
) -> PyResult<Search<'py>> {
    let text=pattern.is_truthy()?.then(||("SELECT f.*, snippet(project_file_fts, 0, '', '', ' … ', 28) AS excerpt \
           FROM project_file_fts JOIN chat_project_files f ON f.seq = project_file_fts.rowid \
           WHERE f.project_id = ? AND project_file_fts MATCH ? AND (f.expires_at IS NULL OR f.expires_at>?) \
           ORDER BY rank, f.id",(pid.clone(),pattern,now.clone())));
    let names = (
        "SELECT * FROM chat_project_files WHERE project_id = ? AND media_id IS NOT NULL \
               AND instr(name_key, ?) > 0 AND (expires_at IS NULL OR expires_at>?) \
               ORDER BY name_key, id",
        (pid.clone(), query, now.clone()),
    );
    let status=indexed.then_some(("SELECT f.id,f.name,f.media_id,m.size,idx.rowid,idx.text='',bad.file_id,f.user_id FROM chat_project_files f \
             LEFT JOIN project_index_failures bad ON bad.file_id=f.id AND bad.media_id=f.media_id \
             JOIN media m ON m.id=f.media_id AND m.user_id=f.user_id \
             LEFT JOIN project_file_fts idx ON idx.rowid=f.seq WHERE f.project_id=? \
             AND (f.expires_at IS NULL OR f.expires_at>?)",(pid,now)));
    Ok((text, names, status))
}

#[pyfunction]
pub(super) fn project_index_write<'py>(
    current: &Value<'py>,
    text: &Value<'py>,
    is_protected: &Value<'py>,
    now: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    let py = current.py();
    if current.is_none() {
        return Ok(None);
    }
    if text.is_none() {
        return Ok(Some(("INSERT OR REPLACE INTO project_index_failures(file_id,media_id,tried_at) VALUES (?,?,?)",
               (current.get_item("id")?,current.get_item("media_id")?,now.call0()?)).into_pyobject(py)?.into_any()));
    }
    let value = if text.is_truthy()?
        && is_protected
            .call1((current.get_item("user_id")?, current.get_item("media_id")?))?
            .is_truthy()?
    {
        PyString::new(py, "").into_any()
    } else {
        text.clone()
    };
    Ok(Some(
        (
            "INSERT INTO project_file_fts(rowid, text) VALUES (?, ?)",
            (current.get_item("seq")?, value),
        )
            .into_pyobject(py)?
            .into_any(),
    ))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(project_tree_query, m)?)?;
    m.add_function(wrap_pyfunction!(project_preserve_members, m)?)?;
    m.add_function(wrap_pyfunction!(project_results, m)?)?;
    m.add_function(wrap_pyfunction!(project_path_id, m)?)?;
    m.add_function(wrap_pyfunction!(project_restore_tree, m)?)?;
    m.add_function(wrap_pyfunction!(project_search_queries, m)?)?;
    m.add_function(wrap_pyfunction!(project_index_write, m)?)?;
    Ok(())
}
